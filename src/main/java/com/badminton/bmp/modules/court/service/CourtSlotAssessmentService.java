package com.badminton.bmp.modules.court.service;

import com.badminton.bmp.common.exception.BusinessException;
import com.badminton.bmp.modules.booking.entity.Booking;
import com.badminton.bmp.modules.booking.mapper.BookingCourtMapper;
import com.badminton.bmp.modules.court.entity.Court;
import com.badminton.bmp.modules.court.mapper.CourtBlockMapper;
import com.badminton.bmp.modules.course.mapper.CourseMapper;
import com.badminton.bmp.modules.venue.entity.Venue;
import com.badminton.bmp.modules.venue.mapper.VenueMapper;
import com.badminton.bmp.modules.venue.support.OpenHours;
import com.badminton.bmp.modules.venue.support.VenueOpenHoursResolver;
import org.springframework.stereotype.Service;

import java.time.LocalDate;
import java.time.LocalTime;

/**
 * 统一判断场地在某个时段为什么能订或不能订。预约冲突、空场查询和客服空闲数都走这里。
 */
@Service
public class CourtSlotAssessmentService {

    private final VenueMapper venueMapper;
    private final VenueOpenHoursResolver openHoursResolver;
    private final BookingCourtMapper bookingCourtMapper;
    private final CourseMapper courseMapper;
    private final CourtBlockMapper courtBlockMapper;

    public CourtSlotAssessmentService(VenueMapper venueMapper,
                                      VenueOpenHoursResolver openHoursResolver,
                                      BookingCourtMapper bookingCourtMapper,
                                      CourseMapper courseMapper,
                                      CourtBlockMapper courtBlockMapper) {
        this.venueMapper = venueMapper;
        this.openHoursResolver = openHoursResolver;
        this.bookingCourtMapper = bookingCourtMapper;
        this.courseMapper = courseMapper;
        this.courtBlockMapper = courtBlockMapper;
    }

    public CourtSlotAssessment assess(Court court, LocalDate date, LocalTime start, LocalTime end, Long excludeBookingId) {
        Venue venue = court == null || court.getVenueId() == null ? null : venueMapper.findById(court.getVenueId());
        return assess(court, venue, date, start, end, excludeBookingId);
    }

    public CourtSlotAssessment assess(Court court, Venue venue, LocalDate date, LocalTime start, LocalTime end, Long excludeBookingId) {
        CourtSlotAssessment result = new CourtSlotAssessment();
        fillPrices(result, court);
        int capacity = resolveCapacity(court);
        result.setCapacity(capacity);
        result.setRemainingSharedPlayers(capacity);

        if (venue == null || venue.getStatus() == null || venue.getStatus() != 1) {
            return block(result, "VENUE_CLOSED", "场馆当前未营业");
        }
        OpenHours hours = openHoursResolver.resolve(venue, date);
        result.setScheduleConfigured(hours.configured());
        if (!hours.configured()) {
            return block(result, "SCHEDULE_UNCONFIGURED", "场馆营业时间未配置");
        }
        if (start == null || end == null || !end.isAfter(start)
                || start.isBefore(hours.open()) || end.isAfter(hours.close())) {
            return block(result, "OUTSIDE_HOURS", "超出营业时间 " + hours.open() + "-" + hours.close());
        }
        if (court.getStatus() != null && court.getStatus() == 0) {
            return block(result, "MAINTENANCE", "场地维护中");
        }
        if (courtBlockMapper.countOverlap(court.getId(), date, start, end) > 0) {
            return block(result, "BLOCKED", "该时段已设为维护");
        }
        if (courseMapper.countOccupying(court.getId(), date, start, end) > 0) {
            return block(result, "COURSE_OCCUPIED", "该时段已排课");
        }

        boolean packageConflict = !bookingCourtMapper.findPackageConflicts(
                court.getId(), date, start, end, excludeBookingId).isEmpty();
        int sharedPlayers = Math.max(0, bookingCourtMapper.sumSharedPlayers(
                court.getId(), date, start, end, excludeBookingId));
        int remaining = Math.max(0, capacity - sharedPlayers);
        result.setSharedPlayers(sharedPlayers);
        result.setRemainingSharedPlayers(packageConflict ? 0 : remaining);

        boolean packageEnabled = Boolean.TRUE.equals(court.getEnablePackageHour());
        boolean sharedEnabled = Boolean.TRUE.equals(court.getEnableSharedHour())
                || Boolean.TRUE.equals(court.getEnableSharedTime());
        boolean availableForPackage = packageEnabled && !packageConflict && sharedPlayers == 0;
        boolean availableForShared = sharedEnabled && !packageConflict && remaining > 0;
        result.setAvailableForPackage(availableForPackage);
        result.setAvailableForShared(availableForShared);

        if (packageConflict) {
            result.setUnavailableReason("PACKAGE_BOOKED");
            result.setUnavailableReasonText("该时段已有包场");
        } else if (sharedPlayers > 0 && !availableForShared && !availableForPackage) {
            if (sharedEnabled) {
                result.setUnavailableReason("SHARED_FULL");
                result.setUnavailableReasonText("拼场人数已满");
            } else if (packageEnabled) {
                result.setUnavailableReason("SHARED_OCCUPIED");
                result.setUnavailableReasonText("该时段已有拼场，无法包场");
            } else {
                result.setUnavailableReason("MODE_DISABLED");
                result.setUnavailableReasonText("当前没有可预约的计费方式");
            }
        } else if (!availableForPackage && !availableForShared) {
            result.setUnavailableReason("MODE_DISABLED");
            result.setUnavailableReasonText("当前没有可预约的计费方式");
        } else if (sharedPlayers > 0) {
            result.setOccupancyHint("已有拼场，还剩" + remaining + "人");
        }
        if (result.isAvailable()) {
            result.setUnavailableReason(null);
            result.setUnavailableReasonText(null);
        }
        return result;
    }

    public void assertBookable(Court court, LocalDate date, LocalTime start, LocalTime end,
                               String bookingMode, int playerCount, Long excludeBookingId) {
        CourtSlotAssessment assessment = assess(court, date, start, end, excludeBookingId);
        String courtName = court != null && court.getCourtName() != null ? court.getCourtName() : "场地";
        if (Booking.MODE_PACKAGE.equals(bookingMode)) {
            if (!assessment.isAvailableForPackage()) {
                throw new BusinessException(message(courtName, assessment, "无法包场"));
            }
            return;
        }
        if (!assessment.isAvailableForShared()) {
            throw new BusinessException(message(courtName, assessment, "无法拼场"));
        }
        if (playerCount > assessment.getRemainingSharedPlayers()) {
            throw new BusinessException("场地[" + courtName + "]拼场还剩"
                    + assessment.getRemainingSharedPlayers() + "人，本次" + playerCount + "人超出容量");
        }
    }

    private String message(String courtName, CourtSlotAssessment assessment, String fallback) {
        String text = assessment.getUnavailableReasonText();
        if (text == null || text.isBlank()) {
            text = fallback;
        }
        return "场地[" + courtName + "]" + text;
    }

    private CourtSlotAssessment block(CourtSlotAssessment result, String reason, String text) {
        result.setAvailableForPackage(false);
        result.setAvailableForShared(false);
        result.setRemainingSharedPlayers(0);
        result.setUnavailableReason(reason);
        result.setUnavailableReasonText(text);
        return result;
    }

    private void fillPrices(CourtSlotAssessment result, Court court) {
        if (court == null) {
            return;
        }
        result.setPricePerHour(court.getPricePerHour());
        result.setPackagePricePerHour(court.getPackagePricePerHour());
        result.setSharedPricePerHour(court.getSharedPricePerHour());
        result.setSharedPricePerTime(court.getSharedPricePerTime());
        result.setEnablePackageHour(Boolean.TRUE.equals(court.getEnablePackageHour()));
        result.setEnableSharedHour(Boolean.TRUE.equals(court.getEnableSharedHour()));
        result.setEnableSharedTime(Boolean.TRUE.equals(court.getEnableSharedTime()));
    }

    private int resolveCapacity(Court court) {
        if (court == null || court.getCapacity() == null || court.getCapacity() < 1) {
            return 4;
        }
        return Math.min(court.getCapacity(), 20);
    }
}
