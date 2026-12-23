package com.badminton.bmp.modules.venue.support;

import com.badminton.bmp.modules.venue.entity.Venue;
import com.badminton.bmp.modules.venue.entity.VenueSchedule;
import com.badminton.bmp.modules.venue.service.VenueScheduleService;
import org.springframework.stereotype.Component;

import java.time.LocalDate;
import java.time.LocalTime;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.List;

/**
 * 按日期解析场馆营业时间。节假日时段只在法定节假日生效。
 */
@Component
public class VenueOpenHoursResolver {

    private static final DateTimeFormatter TIME_FORMAT = DateTimeFormatter.ofPattern("HH:mm");

    private final VenueScheduleService venueScheduleService;

    public VenueOpenHoursResolver(VenueScheduleService venueScheduleService) {
        this.venueScheduleService = venueScheduleService;
    }

    public OpenHours resolve(Venue venue, LocalDate date) {
        if (venue == null || venue.getId() == null || date == null) {
            return OpenHours.missing();
        }
        List<VenueSchedule> schedules = venueScheduleService.findByVenueId(venue.getId());
        if (StatutoryHolidayCalendar.isHoliday(date)) {
            OpenHours holiday = active(schedules, "HOLIDAY");
            if (holiday.configured()) {
                return holiday;
            }
        }
        boolean weekend = date.getDayOfWeek().getValue() >= 6;
        OpenHours primary = active(schedules, weekend ? "WEEKEND" : "WORKDAY");
        if (primary.configured()) {
            return primary;
        }
        OpenHours fallback = active(schedules, weekend ? "WORKDAY" : "WEEKEND");
        if (fallback.configured()) {
            return fallback;
        }
        return parseBusinessHours(venue.getBusinessHours());
    }

    private OpenHours active(List<VenueSchedule> schedules, String type) {
        if (schedules == null) {
            return OpenHours.missing();
        }
        for (VenueSchedule schedule : schedules) {
            if (schedule == null || schedule.getScheduleType() == null) {
                continue;
            }
            if (!type.equalsIgnoreCase(schedule.getScheduleType())) {
                continue;
            }
            if (schedule.getIsActive() != null && schedule.getIsActive() != 1) {
                continue;
            }
            OpenHours hours = OpenHours.of(schedule.getStartTime(), schedule.getEndTime(), type);
            if (hours.configured()) {
                return hours;
            }
        }
        return OpenHours.missing();
    }

    private OpenHours parseBusinessHours(String businessHours) {
        if (businessHours == null || businessHours.isBlank()) {
            return OpenHours.missing();
        }
        String[] parts = businessHours.trim().split("\\s*-\\s*");
        if (parts.length != 2) {
            return OpenHours.missing();
        }
        try {
            LocalTime open = LocalTime.parse(parts[0], TIME_FORMAT);
            LocalTime close = LocalTime.parse(parts[1], TIME_FORMAT);
            return OpenHours.of(open, close, "BUSINESS_HOURS");
        } catch (DateTimeParseException ex) {
            return OpenHours.missing();
        }
    }
}
