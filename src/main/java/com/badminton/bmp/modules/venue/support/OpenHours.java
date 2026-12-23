package com.badminton.bmp.modules.venue.support;

import java.time.LocalTime;

/**
 * 某一天实际生效的营业时间。未配置时 configured 为 false，不使用默认 8:00-22:00。
 */
public record OpenHours(boolean configured, LocalTime open, LocalTime close, String source) {

    public static OpenHours missing() {
        return new OpenHours(false, null, null, "NONE");
    }

    public static OpenHours of(LocalTime open, LocalTime close, String source) {
        if (open == null || close == null || !close.isAfter(open)) {
            return missing();
        }
        return new OpenHours(true, open, close, source);
    }
}
