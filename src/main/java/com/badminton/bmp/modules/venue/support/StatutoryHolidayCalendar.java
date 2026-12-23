package com.badminton.bmp.modules.venue.support;

import java.time.LocalDate;
import java.util.Set;

/**
 * 国务院公布的放假日期（调休上班日不算节假日）。
 * 只覆盖已公布的年份；未收录的日期按普通工作日或周末处理。
 */
public final class StatutoryHolidayCalendar {

    private static final Set<LocalDate> HOLIDAYS = Set.of(
            date(2025, 1, 1),
            date(2025, 1, 28), date(2025, 1, 29), date(2025, 1, 30), date(2025, 1, 31),
            date(2025, 2, 1), date(2025, 2, 2), date(2025, 2, 3), date(2025, 2, 4),
            date(2025, 4, 4), date(2025, 4, 5), date(2025, 4, 6),
            date(2025, 5, 1), date(2025, 5, 2), date(2025, 5, 3), date(2025, 5, 4), date(2025, 5, 5),
            date(2025, 5, 31), date(2025, 6, 1), date(2025, 6, 2),
            date(2025, 10, 1), date(2025, 10, 2), date(2025, 10, 3), date(2025, 10, 4),
            date(2025, 10, 5), date(2025, 10, 6), date(2025, 10, 7), date(2025, 10, 8),
            date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3),
            date(2026, 2, 15), date(2026, 2, 16), date(2026, 2, 17), date(2026, 2, 18), date(2026, 2, 19),
            date(2026, 2, 20), date(2026, 2, 21), date(2026, 2, 22), date(2026, 2, 23),
            date(2026, 4, 4), date(2026, 4, 5), date(2026, 4, 6),
            date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 3), date(2026, 5, 4), date(2026, 5, 5),
            date(2026, 6, 19), date(2026, 6, 20), date(2026, 6, 21),
            date(2026, 9, 25), date(2026, 9, 26), date(2026, 9, 27),
            date(2026, 10, 1), date(2026, 10, 2), date(2026, 10, 3), date(2026, 10, 4),
            date(2026, 10, 5), date(2026, 10, 6), date(2026, 10, 7)
    );

    private StatutoryHolidayCalendar() {
    }

    public static boolean isHoliday(LocalDate date) {
        return date != null && HOLIDAYS.contains(date);
    }

    private static LocalDate date(int year, int month, int day) {
        return LocalDate.of(year, month, day);
    }
}
