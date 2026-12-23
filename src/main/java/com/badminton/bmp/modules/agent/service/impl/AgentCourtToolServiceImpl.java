package com.badminton.bmp.modules.agent.service.impl;

import com.badminton.bmp.common.exception.BusinessException;
import com.badminton.bmp.common.exception.ResourceNotFoundException;
import com.badminton.bmp.common.util.SecurityUtils;
import com.badminton.bmp.modules.agent.dto.AgentCourtAvailabilityDTO;
import com.badminton.bmp.modules.agent.dto.AgentFreeWindowDTO;
import com.badminton.bmp.modules.agent.service.AgentCourtToolService;
import com.badminton.bmp.modules.court.entity.Court;
import com.badminton.bmp.modules.court.service.CourtService;
import com.badminton.bmp.modules.court.service.CourtSlotAssessment;
import com.badminton.bmp.modules.court.service.CourtSlotAssessmentService;
import com.badminton.bmp.modules.venue.entity.Venue;
import com.badminton.bmp.modules.venue.service.VenueService;
import com.badminton.bmp.modules.venue.support.OpenHours;
import com.badminton.bmp.modules.venue.support.VenueOpenHoursResolver;
import org.springframework.stereotype.Service;

import java.time.DateTimeException;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * 场地可用性只读实现。结论来自 {@link CourtSlotAssessmentService}，不另写一套冲突规则。
 */
@Service
public class AgentCourtToolServiceImpl implements AgentCourtToolService {

    private static final int MAX_LIMIT = 50;
    private static final int MAX_WINDOWS = 12;
    private static final int MAX_ADVANCE_DAYS = 30;
    private static final int VENUE_OPEN = 1;
    private static final DateTimeFormatter TIME_FORMAT = DateTimeFormatter.ofPattern("HH:mm");
    private static final Set<String> PERIODS = Set.of("MORNING", "AFTERNOON", "EVENING", "NIGHT", "ALL");

    private final VenueService venueService;
    private final CourtService courtService;
    private final CourtSlotAssessmentService assessmentService;
    private final VenueOpenHoursResolver openHoursResolver;

    public AgentCourtToolServiceImpl(VenueService venueService, CourtService courtService,
                                     CourtSlotAssessmentService assessmentService,
                                     VenueOpenHoursResolver openHoursResolver) {
        this.venueService = venueService;
        this.courtService = courtService;
        this.assessmentService = assessmentService;
        this.openHoursResolver = openHoursResolver;
    }

    @Override
    public List<AgentCourtAvailabilityDTO> queryAvailability(Long venueId, LocalDate date,
                                                             LocalTime startTime, LocalTime endTime, int limit) {
        if (venueId == null) {
            throw new BusinessException(400, "场馆 ID 不能为空");
        }
        validateDate(date);
        validateTimeRange(startTime, endTime);
        enforceVenueScope(venueId);
        Venue venue = requireVenue(venueId);
        List<Court> courts = courtService.findAll(venueId, null, null, 1, clampLimit(limit));
        List<AgentCourtAvailabilityDTO> result = new ArrayList<>();
        if (courts == null) {
            return result;
        }
        for (Court court : courts) {
            if (court != null) {
                result.add(toDto(court, venue, date, startTime, endTime));
            }
        }
        return result;
    }

    @Override
    public List<AgentFreeWindowDTO> queryFreeWindows(Long venueId, LocalDate date, int durationHours, String period, int limit) {
        if (venueId == null) {
            throw new BusinessException(400, "场馆 ID 不能为空");
        }
        validateDate(date);
        int duration = durationHours < 1 ? 1 : Math.min(durationHours, 6);
        int windowLimit = limit <= 0 ? 8 : Math.min(limit, MAX_WINDOWS);
        enforceVenueScope(venueId);
        Venue venue = requireVenue(venueId);
        if (venue.getStatus() == null || venue.getStatus() != VENUE_OPEN) {
            throw new BusinessException(400, "场馆当前未营业，暂不可预约");
        }
        OpenHours hours = openHoursResolver.resolve(venue, date);
        if (!hours.configured()) {
            throw new BusinessException(400, "场馆营业时间未配置");
        }
        LocalTime[] range = intersect(hours, normalizePeriod(period));
        if (range == null) {
            return List.of();
        }
        List<Court> courts = courtService.findAll(venueId, null, null, 1, MAX_LIMIT);
        List<AgentFreeWindowDTO> windows = new ArrayList<>();
        LocalTime cursor = range[0];
        while (windows.size() < windowLimit) {
            LocalTime end;
            try {
                end = cursor.plusHours(duration);
            } catch (DateTimeException ex) {
                break;
            }
            if (end.isAfter(range[1])) {
                break;
            }
            List<AgentCourtAvailabilityDTO> available = new ArrayList<>();
            if (courts != null) {
                for (Court court : courts) {
                    if (court == null) {
                        continue;
                    }
                    AgentCourtAvailabilityDTO dto = toDto(court, venue, date, cursor, end);
                    if (dto.isAvailable()) {
                        available.add(dto);
                    }
                }
            }
            if (!available.isEmpty()) {
                windows.add(new AgentFreeWindowDTO(date.toString(), cursor.format(TIME_FORMAT),
                        end.format(TIME_FORMAT), available));
            }
            try {
                cursor = cursor.plusHours(1);
            } catch (DateTimeException ex) {
                break;
            }
        }
        return mergeAdjacent(windows);
    }

    /**
     * 合并相邻或重叠的窗口，对可用场地取交集：
     * - durationHours == 1 时，相邻窗口（current.end == next.start）合并；
     * - durationHours >= 2 时，滑动步长为 1 小时，相邻窗口会重叠（next.start <= current.end），
     *   对两段都可订的场地，其并集 [current.start, max(current.end, next.end)] 每一分钟都被覆盖，同样安全合并。
     */
    private List<AgentFreeWindowDTO> mergeAdjacent(List<AgentFreeWindowDTO> windows) {
        List<AgentFreeWindowDTO> merged = new ArrayList<>();
        AgentFreeWindowDTO current = null;
        java.util.Map<Long, AgentCourtAvailabilityDTO> currentCourts = new java.util.HashMap<>();
        for (AgentFreeWindowDTO window : windows) {
            java.util.Map<Long, AgentCourtAvailabilityDTO> byCourt = new java.util.LinkedHashMap<>();
            for (AgentCourtAvailabilityDTO court : window.getCourts()) {
                byCourt.put(court.getCourtId(), court);
            }
            if (current != null && window.getStartTime().compareTo(current.getEndTime()) <= 0) {
                java.util.Map<Long, AgentCourtAvailabilityDTO> intersection = new java.util.LinkedHashMap<>();
                String mergedEnd = window.getEndTime().compareTo(current.getEndTime()) > 0
                        ? window.getEndTime()
                        : current.getEndTime();
                for (java.util.Map.Entry<Long, AgentCourtAvailabilityDTO> entry : currentCourts.entrySet()) {
                    if (byCourt.containsKey(entry.getKey())) {
                        AgentCourtAvailabilityDTO mergedCourt = entry.getValue();
                        mergedCourt.setEndTime(mergedEnd);
                        intersection.put(entry.getKey(), mergedCourt);
                    }
                }
                if (!intersection.isEmpty()) {
                    current.setEndTime(mergedEnd);
                    current.setCourts(new ArrayList<>(intersection.values()));
                    currentCourts = intersection;
                    continue;
                }
            }
            current = new AgentFreeWindowDTO(window.getDate(), window.getStartTime(), window.getEndTime(),
                    new ArrayList<>(byCourt.values()));
            currentCourts = byCourt;
            merged.add(current);
        }
        return merged;
    }

    private AgentCourtAvailabilityDTO toDto(Court court, Venue venue, LocalDate date, LocalTime start, LocalTime end) {
        CourtSlotAssessment assessment = assessmentService.assess(court, venue, date, start, end, null);
        AgentCourtAvailabilityDTO dto = new AgentCourtAvailabilityDTO();
        dto.setCourtId(court.getId());
        dto.setCourtCode(court.getCourtCode());
        dto.setCourtName(court.getCourtName());
        dto.setVenueId(court.getVenueId());
        dto.setBillingType(court.getBillingType());
        dto.setPricePerHour(assessment.getPricePerHour());
        dto.setPackagePricePerHour(assessment.getPackagePricePerHour());
        dto.setSharedPricePerHour(assessment.getSharedPricePerHour());
        dto.setSharedPricePerTime(assessment.getSharedPricePerTime());
        dto.setEnablePackageHour(assessment.isEnablePackageHour());
        dto.setEnableSharedHour(assessment.isEnableSharedHour());
        dto.setEnableSharedTime(assessment.isEnableSharedTime());
        dto.setAvailable(assessment.isAvailable());
        dto.setAvailableForPackage(assessment.isAvailableForPackage());
        dto.setAvailableForShared(assessment.isAvailableForShared());
        dto.setUnavailableReason(assessment.getUnavailableReason());
        dto.setUnavailableReasonText(assessment.getUnavailableReasonText());
        dto.setOccupancyHint(assessment.getOccupancyHint());
        dto.setScheduleConfigured(assessment.isScheduleConfigured());
        dto.setCapacity(assessment.getCapacity());
        dto.setSharedPlayers(assessment.getSharedPlayers());
        dto.setRemainingSharedPlayers(assessment.getRemainingSharedPlayers());
        dto.setDate(date.toString());
        dto.setStartTime(start.format(TIME_FORMAT));
        dto.setEndTime(end.format(TIME_FORMAT));
        return dto;
    }

    private Venue requireVenue(Long venueId) {
        Venue venue = venueService.findById(venueId);
        if (venue == null) {
            throw new ResourceNotFoundException("场馆不存在");
        }
        return venue;
    }

    private void enforceVenueScope(Long venueId) {
        if (SecurityUtils.isVenueManager()) {
            Long own = SecurityUtils.getCurrentUserVenueId();
            if (own == null || !own.equals(venueId)) {
                throw new BusinessException(403, "无权查询该场馆的场地");
            }
        }
    }

    private void validateDate(LocalDate date) {
        if (date == null) {
            throw new BusinessException(400, "预约日期不能为空");
        }
        LocalDate today = LocalDate.now();
        if (date.isBefore(today)) {
            throw new BusinessException(400, "预约日期不能早于今天");
        }
        if (date.isAfter(today.plusDays(MAX_ADVANCE_DAYS))) {
            throw new BusinessException(400, "预约日期超出可查询范围");
        }
    }

    private void validateTimeRange(LocalTime startTime, LocalTime endTime) {
        if (startTime == null || endTime == null) {
            throw new BusinessException(400, "开始与结束时间不能为空");
        }
        if (!endTime.isAfter(startTime)) {
            throw new BusinessException(400, "结束时间必须晚于开始时间");
        }
    }

    private int clampLimit(int limit) {
        if (limit <= 0) {
            return 1;
        }
        return Math.min(limit, MAX_LIMIT);
    }

    private String normalizePeriod(String period) {
        if (period == null || period.isBlank()) {
            return "ALL";
        }
        String normalized = period.trim().toUpperCase(Locale.ROOT);
        if (!PERIODS.contains(normalized)) {
            throw new BusinessException(400, "时段参数无效，应为 MORNING、AFTERNOON、EVENING、NIGHT 或 ALL");
        }
        return normalized;
    }

    private LocalTime[] intersect(OpenHours hours, String period) {
        LocalTime periodStart = hours.open();
        LocalTime periodEnd = hours.close();
        switch (period) {
            case "MORNING" -> {
                periodStart = LocalTime.of(6, 0);
                periodEnd = LocalTime.of(12, 0);
            }
            case "AFTERNOON" -> {
                periodStart = LocalTime.of(12, 0);
                periodEnd = LocalTime.of(18, 0);
            }
            case "EVENING" -> {
                periodStart = LocalTime.of(18, 0);
                periodEnd = LocalTime.of(22, 0);
            }
            case "NIGHT" -> {
                periodStart = LocalTime.of(22, 0);
                periodEnd = LocalTime.MAX;
            }
            default -> {
            }
        }
        LocalTime start = periodStart.isAfter(hours.open()) ? periodStart : hours.open();
        LocalTime end = periodEnd.isBefore(hours.close()) ? periodEnd : hours.close();
        if (!end.isAfter(start)) {
            return null;
        }
        return new LocalTime[]{start, end};
    }
}
