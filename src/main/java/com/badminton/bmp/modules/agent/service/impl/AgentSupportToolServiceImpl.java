package com.badminton.bmp.modules.agent.service.impl;

import com.badminton.bmp.common.exception.BusinessException;
import com.badminton.bmp.common.exception.ResourceNotFoundException;
import com.badminton.bmp.common.util.SecurityUtils;
import com.badminton.bmp.modules.agent.dto.AgentSupportHandoffCreateDTO;
import com.badminton.bmp.modules.agent.dto.AgentSupportHandoffDTO;
import com.badminton.bmp.modules.agent.dto.AgentSupportPriceDTO;
import com.badminton.bmp.modules.agent.dto.AgentSupportVenueDTO;
import com.badminton.bmp.modules.agent.service.AgentSupportToolService;
import com.badminton.bmp.modules.court.entity.Court;
import com.badminton.bmp.modules.court.service.CourtService;
import com.badminton.bmp.modules.court.service.CourtSlotAssessment;
import com.badminton.bmp.modules.court.service.CourtSlotAssessmentService;
import com.badminton.bmp.modules.venue.entity.Venue;
import com.badminton.bmp.modules.venue.service.VenueService;
import com.badminton.bmp.modules.venue.support.OpenHours;
import com.badminton.bmp.modules.venue.support.VenueOpenHoursResolver;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * {@link AgentSupportToolService} 默认实现。
 */
@Service
public class AgentSupportToolServiceImpl implements AgentSupportToolService {

    private static final DateTimeFormatter CLOCK = DateTimeFormatter.ofPattern("HH:mm");

    private final VenueService venueService;
    private final CourtService courtService;
    private final CourtSlotAssessmentService assessmentService;
    private final VenueOpenHoursResolver openHoursResolver;

    public AgentSupportToolServiceImpl(VenueService venueService,
                                       CourtService courtService,
                                       CourtSlotAssessmentService assessmentService,
                                       VenueOpenHoursResolver openHoursResolver) {
        this.venueService = venueService;
        this.courtService = courtService;
        this.assessmentService = assessmentService;
        this.openHoursResolver = openHoursResolver;
    }

    @Override
    public AgentSupportVenueDTO getVenueRealtimeStatus(Long venueId) {
        Long targetId = venueId != null ? venueId : 1L;
        enforceVenueScope(targetId);
        Venue venue = venueService.findById(targetId);
        if (venue == null) {
            throw new ResourceNotFoundException("场馆不存在");
        }

        String venueName = venue.getVenueName();
        boolean isOpen = venue.getStatus() != null && venue.getStatus() == 1;
        String status = isOpen ? "open" : "closed";

        Map<String, String> hours = new HashMap<>();
        OpenHours openHours = openHoursResolver.resolve(venue, LocalDate.now());
        if (openHours.configured()) {
            hours.put("open", openHours.open().format(CLOCK));
            hours.put("close", openHours.close().format(CLOCK));
        } else {
            hours.put("open", "");
            hours.put("close", "");
        }

        List<Court> courts = courtService.findAll(targetId, null, null, 1, 500);
        List<Court> activeCourts = new ArrayList<>();
        if (courts != null) {
            for (Court court : courts) {
                if (court != null && (court.getStatus() == null || court.getStatus() != 0)) {
                    activeCourts.add(court);
                }
            }
        }
        int totalCourts = activeCourts.size();
        int availableCourts = countAvailableNow(activeCourts);

        String nowIso = DateTimeFormatter.ISO_INSTANT.format(Instant.now());

        return new AgentSupportVenueDTO(
                String.valueOf(targetId),
                venueName,
                status,
                hours,
                nowIso,
                availableCourts,
                totalCourts
        );
    }

    @Override
    public AgentSupportPriceDTO getVenuePrices(Long venueId) {
        Long targetId = venueId != null ? venueId : 1L;
        enforceVenueScope(targetId);
        Venue venue = venueService.findById(targetId);
        if (venue == null) {
            throw new ResourceNotFoundException("场馆不存在");
        }

        List<AgentSupportPriceDTO.PriceItem> priceList = new ArrayList<>();
        List<Court> courts = courtService.findAll(targetId, null, null, 1, 500);
        if (courts != null) {
            for (Court court : courts) {
                if (court == null) {
                    continue;
                }
                String name = court.getCourtName() != null ? court.getCourtName() : court.getCourtCode();
                if (Boolean.TRUE.equals(court.getEnablePackageHour()) && court.getPackagePricePerHour() != null) {
                    priceList.add(new AgentSupportPriceDTO.PriceItem(name, "包场按小时", court.getPackagePricePerHour(), "小时"));
                }
                if (Boolean.TRUE.equals(court.getEnableSharedHour()) && court.getSharedPricePerHour() != null) {
                    priceList.add(new AgentSupportPriceDTO.PriceItem(name, "拼场按小时", court.getSharedPricePerHour(), "人·小时"));
                }
                if (Boolean.TRUE.equals(court.getEnableSharedTime()) && court.getSharedPricePerTime() != null) {
                    priceList.add(new AgentSupportPriceDTO.PriceItem(name, "拼场按次", court.getSharedPricePerTime(), "人·次"));
                }
            }
        }

        String nowIso = DateTimeFormatter.ISO_INSTANT.format(Instant.now());

        return new AgentSupportPriceDTO(
                String.valueOf(targetId),
                priceList,
                nowIso
        );
    }

    @Override
    public AgentSupportHandoffDTO createHandoff(AgentSupportHandoffCreateDTO createDTO, String idempotencyKey) {
        Long targetId = null;
        if (createDTO != null && createDTO.getVenueId() != null) {
            try {
                targetId = Long.parseLong(createDTO.getVenueId());
            } catch (Exception ignored) {
            }
        }
        enforceVenueScope(targetId);

        String uuidPart = UUID.randomUUID().toString().replace("-", "").substring(0, 8);
        String handoffId = "handoff_" + uuidPart;
        String nowIso = DateTimeFormatter.ISO_INSTANT.format(Instant.now());

        return new AgentSupportHandoffDTO(
                handoffId,
                "pending",
                5,
                nowIso
        );
    }

    private int countAvailableNow(List<Court> courts) {
        if (courts == null || courts.isEmpty()) {
            return 0;
        }
        LocalTime now = LocalTime.now();
        if (now.equals(LocalTime.MAX)) {
            return 0;
        }
        LocalTime probeEnd = now.isAfter(LocalTime.of(23, 59, 58)) ? LocalTime.MAX : now.plusSeconds(1);
        int available = 0;
        for (Court court : courts) {
            if (court == null || (court.getStatus() != null && court.getStatus() == 0)) {
                continue;
            }
            CourtSlotAssessment assessment = assessmentService.assess(court, LocalDate.now(), now, probeEnd, null);
            if (assessment.isAvailable()) {
                available++;
            }
        }
        return available;
    }

    private void enforceVenueScope(Long venueId) {
        if (venueId == null) {
            return;
        }
        if (SecurityUtils.isVenueManager()) {
            Long own = SecurityUtils.getCurrentUserVenueId();
            if (own != null && !own.equals(venueId)) {
                throw new BusinessException(403, "无权访问该场馆客服数据");
            }
        }
    }
}

