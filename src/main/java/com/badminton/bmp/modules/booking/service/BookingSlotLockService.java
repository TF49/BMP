package com.badminton.bmp.modules.booking.service;

import com.badminton.bmp.common.exception.BusinessException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Service;

import java.time.Duration;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.LocalTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Supplier;
import java.util.function.UnaryOperator;

/**
 * 报价后的短时库存锁。Redis 可用时以 Redis 为准（多实例共享），否则退回本机内存。
 *
 * <p>本机内存条目在 Redis 模式下只暂存“写回 Redis 失败”的条目，不再作为 Redis 的镜像，
 * 避免多实例互相覆盖、或实例重启后把已释放的锁“复活”。</p>
 */
@Service
public class BookingSlotLockService {

    public static final Duration TTL = Duration.ofMinutes(8);
    private static final String KEY_PREFIX = "bmp:booking:slot-lock:";
    private static final String EMPTY = "__EMPTY__";
    private static final int MAX_TOKEN_LENGTH = 64;
    private static final int MAX_MEMORY_ENTRIES = 1024;
    private static final int MAX_CAS_ATTEMPTS = 3;
    private static final TypeReference<List<Hold>> HOLD_LIST_TYPE = new TypeReference<>() {
    };
    /** 仅当 Redis 当前值等于读取时的原文才写入/删除，避免读后写覆盖其他实例的更新。 */
    private static final DefaultRedisScript<Long> COMPARE_AND_SET_SCRIPT = new DefaultRedisScript<>(
            "local cur = redis.call('GET', KEYS[1]); "
                    + "if (cur == false and ARGV[1] == '__EMPTY__') or cur == ARGV[1] then "
                    + "  if ARGV[2] == '__EMPTY__' then redis.call('DEL', KEYS[1]); "
                    + "  else redis.call('SET', KEYS[1], ARGV[2], 'PX', ARGV[3]); end "
                    + "  return 1; "
                    + "end; return 0;",
            Long.class);

    private final StringRedisTemplate redis;
    private final ObjectMapper objectMapper;
    /** Redis 模式下仅保存写 Redis 失败的条目；内存模式下保存全部条目。 */
    private final ConcurrentHashMap<String, List<Hold>> memory = new ConcurrentHashMap<>();
    /** 同一 JVM 内按“场地+日期”互斥；跨实例由 Redis CAS 兜底。 */
    private final ConcurrentHashMap<String, Object> locks = new ConcurrentHashMap<>();

    @Autowired
    public BookingSlotLockService(ObjectProvider<StringRedisTemplate> redisProvider) {
        this(redisProvider.getIfAvailable());
    }

    public BookingSlotLockService(StringRedisTemplate redis) {
        this.redis = redis;
        this.objectMapper = new ObjectMapper().registerModule(new JavaTimeModule());
    }

    /**
     * 获取报价短锁。同一用户在同一时段再次报价会顶掉旧锁；多场地按排序后顺序加锁，
     * 在同一临界区内完成“检查 + 写入”，消除同 JVM 并发抢锁的竞态。
     */
    public Grant acquire(Long userId, List<Long> courtIds, LocalDate date, LocalTime start, LocalTime end) {
        Long effectiveUserId = requireUser(userId);
        if (date == null || start == null || end == null || !end.isAfter(start)) {
            throw new BusinessException("无法锁定无效的预约时段");
        }
        List<Long> sortedCourtIds = distinctCourtIds(courtIds);
        if (sortedCourtIds.isEmpty()) {
            throw new BusinessException("无法锁定无效的预约时段");
        }
        Collections.sort(sortedCourtIds);
        String token = UUID.randomUUID().toString().replace("-", "");
        long expiresAt = System.currentTimeMillis() + TTL.toMillis();
        return withCourtLocks(date, sortedCourtIds, 0, () -> {
            List<Long> locked = new ArrayList<>();
            try {
                for (Long courtId : sortedCourtIds) {
                    List<Hold> holds = load(courtId, date);
                    dropExpired(holds);
                    for (Hold hold : holds) {
                        if (overlaps(hold, start, end) && !sameUser(hold, effectiveUserId)) {
                            throw new BusinessException("该时段正在被其他用户确认，请稍后再试");
                        }
                    }
                }
                for (Long courtId : sortedCourtIds) {
                    Hold courtHold = new Hold(token, effectiveUserId, courtId, date, start, end, expiresAt);
                    mutate(courtId, date, holds -> {
                        holds.removeIf(hold -> sameUser(hold, effectiveUserId) && overlaps(hold, start, end));
                        holds.add(courtHold);
                        return holds;
                    });
                    locked.add(courtId);
                }
            } catch (RuntimeException e) {
                for (Long courtId : locked) {
                    releaseHeldUnsafe(token, courtId, date, start, end);
                }
                throw e;
            }
            return new Grant(token, LocalDateTime.now().plus(TTL));
        });
    }

    /** 释放指定令牌持有的锁（确认失败、拒绝或用户放弃时调用），不影响同一用户的其他令牌。 */
    public void release(String token, List<Long> courtIds, LocalDate date, LocalTime start, LocalTime end) {
        if (token == null || token.isBlank() || date == null || start == null || end == null) {
            return;
        }
        for (Long courtId : distinctCourtIds(courtIds)) {
            releaseHeld(token, courtId, date, start, end);
        }
    }

    /** 释放某用户在指定时段上的全部锁（报价失败兜底时使用）。 */
    public void releaseAllByUser(Long userId, List<Long> courtIds, LocalDate date, LocalTime start, LocalTime end) {
        if (userId == null || date == null || start == null || end == null) {
            return;
        }
        for (Long courtId : distinctCourtIds(courtIds)) {
            synchronized (lock(date, courtId)) {
                mutate(courtId, date, holds -> {
                    holds.removeIf(hold -> sameUser(hold, userId) && overlaps(hold, start, end));
                    return holds;
                });
            }
        }
    }

    /**
     * 校验令牌确实持有该用户、该时段、这些场地的锁，确认请求里没有混入令牌之外的场地。
     * 只校验不消费。
     */
    public void assertHeld(Long userId, String token, List<Long> courtIds, LocalDate date, LocalTime start, LocalTime end) {
        requireToken(token);
        List<Long> distinctCourtIds = requireCourtIds(courtIds);
        Long effectiveUserId = requireUser(userId);
        if (date == null || start == null || end == null) {
            throw new BusinessException("报价已过期，请重新报价");
        }
        for (Long courtId : distinctCourtIds) {
            assertTokenPresent(courtId, date, effectiveUserId, token, start, end);
        }
    }

    /**
     * 校验并消费令牌。所有场地都被同一个令牌覆盖时才删除，避免校验失败后锁只剩一半。
     */
    public void assertHeldAndConsume(Long userId, String token, List<Long> courtIds, LocalDate date, LocalTime start, LocalTime end) {
        assertHeld(userId, token, courtIds, date, start, end);
        for (Long courtId : distinctCourtIds(courtIds)) {
            releaseHeld(token, courtId, date, start, end);
        }
    }

    public void assertNotLockedByOthers(Long userId, List<Long> courtIds, LocalDate date, LocalTime start, LocalTime end) {
        if (courtIds == null || date == null || start == null || end == null) {
            return;
        }
        for (Long courtId : distinctCourtIds(courtIds)) {
            synchronized (lock(date, courtId)) {
                List<Hold> holds = load(courtId, date);
                boolean changed = dropExpired(holds);
                for (Hold hold : holds) {
                    if (overlaps(hold, start, end) && !sameUser(hold, userId)) {
                        if (changed) {
                            mutate(courtId, date, current -> current);
                        }
                        throw new BusinessException("该时段正在被其他用户确认，请稍后再试");
                    }
                }
                if (changed) {
                    mutate(courtId, date, current -> current);
                }
            }
        }
    }

    private void assertTokenPresent(Long courtId, LocalDate date, long userId, String token, LocalTime start, LocalTime end) {
        synchronized (lock(date, courtId)) {
            List<Hold> holds = load(courtId, date);
            dropExpired(holds);
            boolean matched = holds.stream().anyMatch(hold -> matchesToken(hold, userId, token, start, end));
            if (!matched) {
                throw new BusinessException("报价已过期，请重新报价");
            }
        }
    }

    private void releaseHeld(String token, Long courtId, LocalDate date, LocalTime start, LocalTime end) {
        synchronized (lock(date, courtId)) {
            releaseHeldUnsafe(token, courtId, date, start, end);
        }
    }

    private void releaseHeldUnsafe(String token, Long courtId, LocalDate date, LocalTime start, LocalTime end) {
        mutate(courtId, date, holds -> {
            holds.removeIf(hold -> token.equals(hold.token) && sameSlot(hold, start, end));
            return holds;
        });
    }

    private <T> T withCourtLocks(LocalDate date, List<Long> sortedCourtIds, int idx, Supplier<T> action) {
        if (idx >= sortedCourtIds.size()) {
            return action.get();
        }
        synchronized (lock(date, sortedCourtIds.get(idx))) {
            return withCourtLocks(date, sortedCourtIds, idx + 1, action);
        }
    }

    private void requireToken(String token) {
        if (token == null || token.isBlank() || token.length() > MAX_TOKEN_LENGTH) {
            throw new BusinessException("报价已过期，请重新报价");
        }
    }

    private List<Long> requireCourtIds(List<Long> courtIds) {
        List<Long> distinct = distinctCourtIds(courtIds);
        if (distinct.isEmpty()) {
            throw new BusinessException("报价已过期，请重新报价");
        }
        return distinct;
    }

    private Long requireUser(Long userId) {
        if (userId == null) {
            throw new BusinessException(401, "缺少用户上下文");
        }
        return userId;
    }

    private List<Long> distinctCourtIds(List<Long> courtIds) {
        if (courtIds == null) {
            return new ArrayList<>();
        }
        List<Long> distinct = new ArrayList<>(new LinkedHashSet<>(courtIds));
        distinct.removeIf(Objects::isNull);
        return distinct;
    }

    private boolean matchesToken(Hold hold, long userId, String token, LocalTime start, LocalTime end) {
        return token.equals(hold.token) && hold.userId == userId && sameSlot(hold, start, end);
    }

    private boolean sameUser(Hold hold, Long userId) {
        return userId != null && hold.userId == userId;
    }

    private boolean overlaps(Hold hold, LocalTime start, LocalTime end) {
        return hold.start.isBefore(end) && hold.end.isAfter(start);
    }

    private boolean sameSlot(Hold hold, LocalTime start, LocalTime end) {
        return hold.start.equals(start) && hold.end.equals(end);
    }

    private boolean dropExpired(List<Hold> holds) {
        long now = System.currentTimeMillis();
        return holds.removeIf(hold -> hold.expiresAt <= now);
    }

    private List<Hold> load(Long courtId, LocalDate date) {
        List<Hold> holds = new ArrayList<>();
        Snapshot snapshot = readRedis(courtId, date);
        if (snapshot.error) {
            // Redis 读失败时只能用本机暂存条目兜底，绝不能当成“没有锁”。
            return local(courtId, date);
        }
        if (snapshot.value != null) {
            try {
                List<Hold> parsed = objectMapper.readValue(snapshot.value, HOLD_LIST_TYPE);
                if (parsed != null) {
                    holds.addAll(parsed);
                }
            } catch (Exception ex) {
                return local(courtId, date);
            }
        }
        List<Hold> overflow = memory.get(memoryKey(courtId, date));
        if (overflow != null) {
            holds.addAll(overflow);
        }
        return holds;
    }

    private List<Hold> local(Long courtId, LocalDate date) {
        List<Hold> local = memory.get(memoryKey(courtId, date));
        return local != null ? new ArrayList<>(local) : new ArrayList<>();
    }

    /**
     * 基于最新快照原子应用变更并写回。Redis 模式下使用 Lua CAS 重试，每次冲突都重新读取最新快照
     * 并重放同一变更函数，避免误删其他实例刚写入的条目或复活已释放的锁。
     */
    private void mutate(Long courtId, LocalDate date, UnaryOperator<List<Hold>> mutator) {
        evictExpiredMemoryIfNeeded();
        String memoryKey = memoryKey(courtId, date);
        if (redis == null) {
            List<Hold> holds = local(courtId, date);
            dropExpired(holds);
            holds = mutator.apply(holds);
            dropExpired(holds);
            storeLocal(courtId, date, holds);
            return;
        }
        for (int attempt = 0; attempt < MAX_CAS_ATTEMPTS; attempt++) {
            Snapshot snapshot = readRedis(courtId, date);
            if (snapshot.error) {
                List<Hold> fallback = local(courtId, date);
                dropExpired(fallback);
                fallback = mutator.apply(fallback);
                dropExpired(fallback);
                storeLocal(courtId, date, fallback);
                return;
            }
            List<Hold> current = mergeLists(readValue(snapshot), local(courtId, date));
            boolean expiredDropped = dropExpired(current);
            List<Hold> before = copy(current);
            List<Hold> updated = mutator.apply(current);
            dropExpired(updated);
            if (!expiredDropped && sameHolds(before, updated)) {
                return;
            }
            String expected = snapshot.value != null ? snapshot.value : EMPTY;
            try {
                Long applied;
                if (updated.isEmpty()) {
                    applied = redis.execute(COMPARE_AND_SET_SCRIPT,
                            List.of(key(courtId, date)), expected, EMPTY, "0");
                } else {
                    long maxExpiry = updated.stream().mapToLong(hold -> hold.expiresAt).max()
                            .orElse(System.currentTimeMillis());
                    long ttlMillis = Math.max(1000L, maxExpiry - System.currentTimeMillis());
                    String payload = objectMapper.writeValueAsString(updated);
                    applied = redis.execute(COMPARE_AND_SET_SCRIPT,
                            List.of(key(courtId, date)), expected, payload, String.valueOf(ttlMillis));
                }
                if (applied != null && applied > 0) {
                    memory.remove(memoryKey);
                    return;
                }
            } catch (Exception ex) {
                storeLocal(courtId, date, updated);
                return;
            }
        }
        // 连续 CAS 冲突后：基于最新本机与 Redis 快照执行一次变更并暂存本机，避免丢失本次更新。
        Snapshot latest = readRedis(courtId, date);
        List<Hold> merged = latest.error ? local(courtId, date) : mergeLists(readValue(latest), local(courtId, date));
        dropExpired(merged);
        merged = mutator.apply(merged);
        dropExpired(merged);
        storeLocal(courtId, date, merged);
    }

    private boolean sameHolds(List<Hold> a, List<Hold> b) {
        if (a.size() != b.size()) {
            return false;
        }
        for (int i = 0; i < a.size(); i++) {
            Hold x = a.get(i);
            Hold y = b.get(i);
            if (!Objects.equals(x.token, y.token) || x.userId != y.userId || x.courtId != y.courtId
                    || !Objects.equals(x.date, y.date) || !Objects.equals(x.start, y.start)
                    || !Objects.equals(x.end, y.end) || x.expiresAt != y.expiresAt) {
                return false;
            }
        }
        return true;
    }

    private void evictExpiredMemoryIfNeeded() {
        if (memory.size() < MAX_MEMORY_ENTRIES) {
            return;
        }
        long now = System.currentTimeMillis();
        memory.entrySet().removeIf(entry -> {
            List<Hold> list = entry.getValue();
            return list == null || list.isEmpty() || list.stream().allMatch(hold -> hold.expiresAt <= now);
        });
    }

    private List<Hold> readValue(Snapshot snapshot) {
        List<Hold> holds = new ArrayList<>();
        if (snapshot.value == null) {
            return holds;
        }
        try {
            List<Hold> parsed = objectMapper.readValue(snapshot.value, HOLD_LIST_TYPE);
            if (parsed != null) {
                holds.addAll(parsed);
            }
        } catch (Exception ignored) {
            // 解析失败按空列表处理。
        }
        return holds;
    }

    private List<Hold> mergeLists(List<Hold> base, List<Hold> extra) {
        List<Hold> merged = new ArrayList<>(base);
        for (Hold hold : extra) {
            boolean duplicate = merged.stream().anyMatch(item ->
                    Objects.equals(item.token, hold.token) && Objects.equals(item.courtId, hold.courtId));
            if (!duplicate) {
                merged.add(hold);
            }
        }
        return merged;
    }

    private void storeLocal(Long courtId, LocalDate date, List<Hold> holds) {
        String memoryKey = memoryKey(courtId, date);
        if (holds.isEmpty()) {
            memory.remove(memoryKey);
        } else {
            memory.put(memoryKey, copy(holds));
        }
    }

    private Snapshot readRedis(Long courtId, LocalDate date) {
        if (redis == null) {
            return new Snapshot(null, false);
        }
        try {
            return new Snapshot(redis.opsForValue().get(key(courtId, date)), false);
        } catch (Exception ex) {
            return new Snapshot(null, true);
        }
    }

    private List<Hold> copy(List<Hold> holds) {
        List<Hold> copies = new ArrayList<>(holds.size());
        for (Hold hold : holds) {
            copies.add(new Hold(hold.token, hold.userId, hold.courtId, hold.date, hold.start, hold.end, hold.expiresAt));
        }
        return copies;
    }

    private String key(Long courtId, LocalDate date) {
        return KEY_PREFIX + courtId + ":" + date;
    }

    private String memoryKey(Long courtId, LocalDate date) {
        return courtId + "|" + date;
    }

    private Object lock(LocalDate date, Long courtId) {
        return locks.computeIfAbsent(memoryKey(courtId, date), k -> new Object());
    }

    private record Snapshot(String value, boolean error) {
    }

    public record Grant(String token, LocalDateTime expiresAt) {
    }

    public static final class Hold {
        public String token;
        public long userId;
        public long courtId;
        public LocalDate date;
        public LocalTime start;
        public LocalTime end;
        public long expiresAt;

        public Hold() {
        }

        public Hold(String token, long userId, long courtId, LocalDate date, LocalTime start, LocalTime end, long expiresAt) {
            this.token = token;
            this.userId = userId;
            this.courtId = courtId;
            this.date = date;
            this.start = start;
            this.end = end;
            this.expiresAt = expiresAt;
        }
    }
}
