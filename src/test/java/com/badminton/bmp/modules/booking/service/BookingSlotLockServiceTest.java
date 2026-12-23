package com.badminton.bmp.modules.booking.service;

import com.badminton.bmp.common.exception.BusinessException;
import org.junit.jupiter.api.Test;

import java.time.LocalDate;
import java.time.LocalTime;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

/**
 * 报价短锁（无 Redis 的内存降级路径）行为测试。
 */
class BookingSlotLockServiceTest {

    private static final LocalDate DATE = LocalDate.now().plusDays(1);
    private static final LocalTime START = LocalTime.of(19, 0);
    private static final LocalTime END = LocalTime.of(21, 0);
    private static final long ALICE = 1L;
    private static final long BOB = 2L;
    private static final long CAROL = 3L;

    private final BookingSlotLockService service =
            new BookingSlotLockService((org.springframework.data.redis.core.StringRedisTemplate) null);

    @Test
    void otherUserCannotAcquireHeldSlot() {
        service.acquire(ALICE, List.of(10L), DATE, START, END);

        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.acquire(BOB, List.of(10L), DATE, START, END));
        assertEquals(400, ex.getCode());
    }

    @Test
    void sameUserReplacesOwnHold() {
        BookingSlotLockService.Grant first = service.acquire(ALICE, List.of(10L), DATE, START, END);
        service.acquire(ALICE, List.of(10L), DATE, START, END);

        assertThrows(BusinessException.class, () -> service.assertHeld(ALICE, first.token(),
                List.of(10L), DATE, START, END));
        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.assertHeld(ALICE, first.token(), List.of(10L), DATE, START, END));
        assertEquals(400, ex.getCode());
    }

    @Test
    void acquireFailsCleanlyWithoutPartialHold() {
        service.acquire(ALICE, List.of(11L), DATE, START, END);

        assertThrows(BusinessException.class,
                () -> service.acquire(BOB, List.of(10L, 11L), DATE, START, END));

        // 10 号场地没有被 BOB 占住，ALICE 立刻可以锁到。
        assertDoesNotThrow(() -> service.assertHeld(ALICE, service.acquire(ALICE, List.of(10L), DATE, START, END).token(),
                List.of(10L), DATE, START, END));
    }

    @Test
    void tokenOnlyCoversQuotedCourts() {
        BookingSlotLockService.Grant grant = service.acquire(ALICE, List.of(10L), DATE, START, END);

        assertThrows(BusinessException.class, () -> service.assertHeld(ALICE, grant.token(),
                List.of(10L, 11L), DATE, START, END));
    }

    @Test
    void consumeAllowsOthersToHoldAfterwards() {
        BookingSlotLockService.Grant grant = service.acquire(ALICE, List.of(10L, 11L), DATE, START, END);

        assertDoesNotThrow(() -> service.assertHeldAndConsume(ALICE, grant.token(),
                List.of(10L, 11L), DATE, START, END));
        assertThrows(BusinessException.class, () -> service.assertHeldAndConsume(ALICE, grant.token(),
                List.of(10L, 11L), DATE, START, END));
        assertDoesNotThrow(() -> service.acquire(BOB, List.of(10L, 11L), DATE, START, END));
    }

    @Test
    void failedHeldCheckDoesNotConsume() {
        BookingSlotLockService.Grant grant = service.acquire(ALICE, List.of(10L), DATE, START, END);

        assertThrows(BusinessException.class, () -> service.assertHeldAndConsume(ALICE, grant.token(),
                List.of(10L, 99L), DATE, START, END));
        // 校验失败后 10 号场地的锁仍在。
        assertDoesNotThrow(() -> service.assertHeld(ALICE, grant.token(), List.of(10L), DATE, START, END));
    }

    @Test
    void releaseByTokenKeepsSameUserOtherHolds() {
        BookingSlotLockService.Grant morning = service.acquire(ALICE, List.of(10L), DATE, LocalTime.of(9, 0), LocalTime.of(11, 0));
        BookingSlotLockService.Grant evening = service.acquire(ALICE, List.of(10L), DATE, START, END);

        service.release(morning.token(), List.of(10L), DATE, LocalTime.of(9, 0), LocalTime.of(11, 0));

        assertThrows(BusinessException.class, () -> service.assertHeld(ALICE, morning.token(),
                List.of(10L), DATE, LocalTime.of(9, 0), LocalTime.of(11, 0)));
        assertDoesNotThrow(() -> service.assertHeld(ALICE, evening.token(), List.of(10L), DATE, START, END));
    }

    @Test
    void releaseAllByUserFreesQuotedSlot() {
        service.acquire(ALICE, List.of(10L), DATE, START, END);

        service.releaseAllByUser(ALICE, List.of(10L), DATE, START, END);

        assertDoesNotThrow(() -> service.acquire(BOB, List.of(10L), DATE, START, END));
    }

    @Test
    void missingUserIsRejected() {
        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.acquire(null, List.of(10L), DATE, START, END));
        assertEquals(401, ex.getCode());
    }

    @Test
    void missingOrOverlongTokenIsRejected() {
        assertEquals(400, assertThrows(BusinessException.class,
                () -> service.assertHeld(ALICE, null, List.of(10L), DATE, START, END)).getCode());
        assertEquals(400, assertThrows(BusinessException.class,
                () -> service.assertHeld(ALICE, "x".repeat(65), List.of(10L), DATE, START, END)).getCode());
        assertEquals(400, assertThrows(BusinessException.class,
                () -> service.assertHeldAndConsume(CAROL, "", List.of(10L), DATE, START, END)).getCode());
    }

    @Test
    void concurrentAcquireAllowsOnlyOneWinner() throws Exception {
        java.util.concurrent.CountDownLatch ready = new java.util.concurrent.CountDownLatch(2);
        java.util.concurrent.CountDownLatch start = new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicInteger successes = new java.util.concurrent.atomic.AtomicInteger();
        java.util.concurrent.ExecutorService pool = java.util.concurrent.Executors.newFixedThreadPool(2);
        try {
            var f1 = pool.submit(() -> {
                ready.countDown();
                try {
                    start.await();
                    service.acquire(ALICE, List.of(20L, 21L), DATE, START, END);
                    successes.incrementAndGet();
                } catch (BusinessException ignored) {
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            });
            var f2 = pool.submit(() -> {
                ready.countDown();
                try {
                    start.await();
                    service.acquire(BOB, List.of(21L, 20L), DATE, START, END);
                    successes.incrementAndGet();
                } catch (BusinessException ignored) {
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            });
            ready.await();
            start.countDown();
            f1.get();
            f2.get();
            assertEquals(1, successes.get());
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    @SuppressWarnings("unchecked")
    void redisCasRetryPreservesConcurrentOtherHoldOnRelease() {
        org.springframework.data.redis.core.StringRedisTemplate redis =
                org.mockito.Mockito.mock(org.springframework.data.redis.core.StringRedisTemplate.class);
        org.springframework.data.redis.core.ValueOperations<String, String> valueOps =
                org.mockito.Mockito.mock(org.springframework.data.redis.core.ValueOperations.class);
        org.mockito.Mockito.when(redis.opsForValue()).thenReturn(valueOps);

        java.util.concurrent.atomic.AtomicReference<String> stored = new java.util.concurrent.atomic.AtomicReference<>(null);
        java.util.concurrent.atomic.AtomicBoolean injectedConflict = new java.util.concurrent.atomic.AtomicBoolean(false);
        org.mockito.Mockito.when(valueOps.get(org.mockito.ArgumentMatchers.anyString()))
                .thenAnswer(inv -> stored.get());
        org.mockito.Mockito.when(redis.execute(
                org.mockito.ArgumentMatchers.any(org.springframework.data.redis.core.script.RedisScript.class),
                org.mockito.ArgumentMatchers.anyList(),
                org.mockito.ArgumentMatchers.any(),
                org.mockito.ArgumentMatchers.any(),
                org.mockito.ArgumentMatchers.any()
        )).thenAnswer(inv -> {
            String expected = inv.getArgument(2);
            String next = inv.getArgument(3);
            if ("__EMPTY__".equals(next) && !injectedConflict.getAndSet(true)) {
                // 模拟删除前另一个实例在同时段之外新增了一条有效锁。
                com.fasterxml.jackson.databind.ObjectMapper mapper =
                        new com.fasterxml.jackson.databind.ObjectMapper().registerModule(new com.fasterxml.jackson.datatype.jsr310.JavaTimeModule());
                List<BookingSlotLockService.Hold> cur = mapper.readValue(expected,
                        new com.fasterxml.jackson.core.type.TypeReference<List<BookingSlotLockService.Hold>>() {});
                cur.add(new BookingSlotLockService.Hold("bob-tok", BOB, 10L, DATE,
                        LocalTime.of(14, 0), LocalTime.of(15, 0), System.currentTimeMillis() + 60_000));
                stored.set(mapper.writeValueAsString(cur));
                return 0L;
            }
            String curVal = stored.get() == null ? "__EMPTY__" : stored.get();
            if (!curVal.equals(expected)) {
                return 0L;
            }
            stored.set("__EMPTY__".equals(next) ? null : next);
            return 1L;
        });

        BookingSlotLockService redisService = new BookingSlotLockService(redis);
        BookingSlotLockService.Grant aliceGrant = redisService.acquire(ALICE, List.of(10L), DATE, START, END);
        redisService.release(aliceGrant.token(), List.of(10L), DATE, START, END);

        assertThrows(BusinessException.class, () -> redisService.assertHeld(ALICE, aliceGrant.token(),
                List.of(10L), DATE, START, END));
        assertDoesNotThrow(() -> redisService.assertHeld(BOB, "bob-tok",
                List.of(10L), DATE, LocalTime.of(14, 0), LocalTime.of(15, 0)));
    }
}
