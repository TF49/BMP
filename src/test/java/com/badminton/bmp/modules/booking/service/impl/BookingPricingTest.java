package com.badminton.bmp.modules.booking.service.impl;

import com.badminton.bmp.modules.booking.entity.Booking;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;

import static org.junit.jupiter.api.Assertions.assertEquals;

/**
 * 预约计价口径测试：拼场按每人计费，包场按整场计费。
 */
class BookingPricingTest {

    private final BookingServiceImpl service = new BookingServiceImpl();

    @Test
    void sharedHourMultipliesByDurationAndPlayerCount() {
        BigDecimal amount = service.calculateLineAmount(
                new BigDecimal("40.00"), Booking.PRICING_SHARED_HOUR, 2, 3);
        assertEquals(new BigDecimal("240.00"), amount);
    }

    @Test
    void sharedTimeMultipliesByPlayerCountOnly() {
        BigDecimal amount = service.calculateLineAmount(
                new BigDecimal("48.00"), Booking.PRICING_SHARED_TIME, 3, 2);
        assertEquals(new BigDecimal("96.00"), amount);
    }

    @Test
    void packageHourIgnoresPlayerCount() {
        BigDecimal amount = service.calculateLineAmount(
                new BigDecimal("80.00"), Booking.PRICING_PACKAGE_HOUR, 2, 4);
        assertEquals(new BigDecimal("160.00"), amount);
    }

    @Test
    void clampsNonPositivePlayerCountToOne() {
        BigDecimal amount = service.calculateLineAmount(
                new BigDecimal("40.00"), Booking.PRICING_SHARED_HOUR, 2, 0);
        assertEquals(new BigDecimal("80.00"), amount);
    }
}
