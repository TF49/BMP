package com.badminton.bmp.modules.agent.support;

import com.badminton.bmp.common.exception.BusinessException;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.Optional;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataAccessException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.lang.Nullable;
import org.springframework.stereotype.Component;

/**
 * Agent 写动作幂等基础设施（第四防线：幂等处理）。
 *
 * <p>优先基于 Redis 原子 {@code setIfAbsent} 实现：首次以 {@code Idempotency-Key} 抢占
 * {@link AgentActionStatus#PENDING} 记录并放行执行；重复请求读取既有记录，从而在
 * 确认/拒绝动作上做到"只执行一次并可回放首次结果"。本地无 Redis 或 Redis 不可达时
 * 自动降级为带 TTL 的线程安全内存存储，保证开发与单机环境可用。</p>
 */
@Component
public class AgentActionIdempotencyService {

    private static final Logger log = LoggerFactory.getLogger(AgentActionIdempotencyService.class);
    private static final String KEY_PREFIX = "agent:idem:";
    private static final long DEFAULT_TTL_SECONDS = 3600L;
    private static final int MAX_MEMORY_ENTRIES = 10000;

    @Nullable
    private final StringRedisTemplate redisTemplate;
    private final ObjectMapper objectMapper;
    private final ConcurrentMap<String, MemoryEntry> memoryStore = new ConcurrentHashMap<>();

    @Autowired
    public AgentActionIdempotencyService(@Autowired(required = false) @Nullable StringRedisTemplate redisTemplate) {
        this.redisTemplate = redisTemplate;
        this.objectMapper = new ObjectMapper();
    }

    /**
     * 尝试开始一次幂等操作。
     *
     * @param idempotencyKey 幂等键，不能为空
     * @return 首次抢占成功返回空（调用方应执行业务并随后调用
     *         {@link #complete}）；键已存在则返回既有记录（重复请求）
     */
    public Optional<Record> begin(String idempotencyKey) {
        String redisKey = redisKey(idempotencyKey);
        if (redisTemplate != null) {
            try {
                String pending = write(new Record(AgentActionStatus.PENDING, null));
                Boolean created = redisTemplate.opsForValue()
                        .setIfAbsent(redisKey, pending, DEFAULT_TTL_SECONDS, TimeUnit.SECONDS);
                if (Boolean.TRUE.equals(created)) {
                    return Optional.empty();
                }
                String existing = redisTemplate.opsForValue().get(redisKey);
                if (existing == null) {
                    return Optional.empty();
                }
                return Optional.of(read(existing));
            } catch (DataAccessException e) {
                log.warn("Redis 幂等存储不可用，降级为内存模式: {}", e.getMessage());
            }
        }
        return beginInMemory(redisKey);
    }

    /**
     * 将 {@link AgentActionStatus#PENDING} 记录一次性终结为确认或拒绝。
     *
     * @param idempotencyKey 幂等键
     * @param finalStatus    终态，仅允许 {@code CONFIRMED} 或 {@code REJECTED}
     * @param resultJson     首次执行结果（可为空），用于后续重复请求回放
     * @throws BusinessException 记录不存在（410）或已终结（409）
     */
    public void complete(String idempotencyKey, AgentActionStatus finalStatus, String resultJson) {
        if (finalStatus != AgentActionStatus.CONFIRMED && finalStatus != AgentActionStatus.REJECTED) {
            throw new IllegalArgumentException("终态只能是 CONFIRMED 或 REJECTED");
        }
        String redisKey = redisKey(idempotencyKey);
        if (redisTemplate != null) {
            try {
                String existing = redisTemplate.opsForValue().get(redisKey);
                if (existing == null) {
                    if (memoryStore.containsKey(redisKey)) {
                        completeInMemory(redisKey, finalStatus, resultJson);
                        return;
                    }
                    throw new BusinessException(410, "操作已过期，请重新发起");
                }
                Record current = read(existing);
                if (current.status() != AgentActionStatus.PENDING) {
                    throw new BusinessException(409, "该操作已处理，请勿重复提交");
                }
                redisTemplate.opsForValue()
                        .set(redisKey, write(new Record(finalStatus, resultJson)), DEFAULT_TTL_SECONDS, TimeUnit.SECONDS);
                return;
            } catch (DataAccessException e) {
                log.warn("Redis 幂等提交不可用，降级为内存模式: {}", e.getMessage());
            }
        }
        completeInMemory(redisKey, finalStatus, resultJson);
    }

    /**
     * 释放尚未终结（{@link AgentActionStatus#PENDING}）的幂等占位锁。
     *
     * <p>用于下游超时、参数校验失败等未完成业务提交的场景，避免重试被永久阻塞；
     * 已进入 {@code CONFIRMED}/{@code REJECTED} 终态的记录绝不被删除。</p>
     */
    public void abort(String idempotencyKey) {
        if (idempotencyKey == null || idempotencyKey.isBlank()) {
            return;
        }
        String redisKey = KEY_PREFIX + idempotencyKey;
        if (redisTemplate != null) {
            try {
                String existing = redisTemplate.opsForValue().get(redisKey);
                if (existing != null) {
                    Record current = read(existing);
                    if (current.status() == AgentActionStatus.PENDING) {
                        redisTemplate.delete(redisKey);
                    }
                }
            } catch (DataAccessException e) {
                log.warn("Redis 幂等回滚不可用，尝试清理内存记录: {}", e.getMessage());
            }
        }
        memoryStore.computeIfPresent(redisKey, (k, entry) ->
                entry.record().status() == AgentActionStatus.PENDING ? null : entry);
    }

    private Optional<Record> beginInMemory(String key) {
        long now = System.currentTimeMillis();
        evictExpired(now);
        long expiresAt = now + DEFAULT_TTL_SECONDS * 1000L;
        MemoryEntry pendingEntry = new MemoryEntry(new Record(AgentActionStatus.PENDING, null), expiresAt);

        final Record[] existingHolder = new Record[1];
        memoryStore.compute(key, (k, current) -> {
            if (current == null || current.expiresAtMillis() <= now) {
                existingHolder[0] = null;
                return pendingEntry;
            }
            existingHolder[0] = current.record();
            return current;
        });
        return Optional.ofNullable(existingHolder[0]);
    }

    private void completeInMemory(String key, AgentActionStatus finalStatus, String resultJson) {
        long now = System.currentTimeMillis();
        long expiresAt = now + DEFAULT_TTL_SECONDS * 1000L;
        memoryStore.compute(key, (k, current) -> {
            if (current == null || current.expiresAtMillis() <= now) {
                throw new BusinessException(410, "操作已过期，请重新发起");
            }
            if (current.record().status() != AgentActionStatus.PENDING) {
                throw new BusinessException(409, "该操作已处理，请勿重复提交");
            }
            return new MemoryEntry(new Record(finalStatus, resultJson), expiresAt);
        });
    }

    private void evictExpired(long now) {
        if (memoryStore.size() >= MAX_MEMORY_ENTRIES) {
            memoryStore.entrySet().removeIf(e -> e.getValue().expiresAtMillis() <= now);
        }
    }

    private String redisKey(String idempotencyKey) {
        if (idempotencyKey == null || idempotencyKey.isBlank()) {
            throw new BusinessException(400, "缺少幂等键");
        }
        return KEY_PREFIX + idempotencyKey;
    }

    private String write(Record record) {
        try {
            return objectMapper.writeValueAsString(record);
        } catch (JsonProcessingException e) {
            throw new BusinessException(500, "幂等记录序列化失败");
        }
    }

    private Record read(String json) {
        try {
            return objectMapper.readValue(json, Record.class);
        } catch (JsonProcessingException e) {
            throw new BusinessException(500, "幂等记录解析失败");
        }
    }

    /** 幂等记录：当前状态与首次执行结果。 */
    public record Record(AgentActionStatus status, String resultJson) {
    }

    private record MemoryEntry(Record record, long expiresAtMillis) {
    }
}
