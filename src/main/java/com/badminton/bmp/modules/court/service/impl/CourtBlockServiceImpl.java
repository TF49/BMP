package com.badminton.bmp.modules.court.service.impl;

import com.badminton.bmp.common.exception.BusinessException;
import com.badminton.bmp.common.exception.ResourceNotFoundException;
import com.badminton.bmp.common.util.SecurityUtils;
import com.badminton.bmp.modules.booking.mapper.BookingCourtMapper;
import com.badminton.bmp.modules.course.mapper.CourseMapper;
import com.badminton.bmp.modules.court.entity.Court;
import com.badminton.bmp.modules.court.entity.CourtBlock;
import com.badminton.bmp.modules.court.mapper.CourtBlockMapper;
import com.badminton.bmp.modules.court.mapper.CourtMapper;
import com.badminton.bmp.modules.court.service.CourtBlockService;
import com.badminton.bmp.modules.system.entity.User;
import org.springframework.stereotype.Service;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;

@Service
public class CourtBlockServiceImpl implements CourtBlockService {

    private final CourtBlockMapper courtBlockMapper;
    private final CourtMapper courtMapper;
    private final BookingCourtMapper bookingCourtMapper;
    private final CourseMapper courseMapper;

    public CourtBlockServiceImpl(CourtBlockMapper courtBlockMapper,
                                 CourtMapper courtMapper,
                                 BookingCourtMapper bookingCourtMapper,
                                 CourseMapper courseMapper) {
        this.courtBlockMapper = courtBlockMapper;
        this.courtMapper = courtMapper;
        this.bookingCourtMapper = bookingCourtMapper;
        this.courseMapper = courseMapper;
    }

    @Override
    public List<CourtBlock> list(Long courtId, LocalDate fromDate, LocalDate toDate) {
        Court court = requireManagedCourt(courtId);
        LocalDate from = fromDate != null ? fromDate : LocalDate.now();
        LocalDate to = toDate != null ? toDate : from.plusDays(30);
        if (to.isBefore(from)) {
            throw new BusinessException("结束日期不能早于开始日期");
        }
        return courtBlockMapper.findByCourtAndRange(court.getId(), from, to);
    }

    @Override
    public CourtBlock add(CourtBlock block) {
        if (block == null) {
            throw new BusinessException("维护时段不能为空");
        }
        Court court = requireManagedCourt(block.getCourtId());
        if (block.getBlockDate() == null || block.getStartTime() == null || block.getEndTime() == null) {
            throw new BusinessException("维护日期和起止时间不能为空");
        }
        if (!block.getEndTime().isAfter(block.getStartTime())) {
            throw new BusinessException("维护结束时间必须晚于开始时间");
        }
        if (block.getBlockDate().isBefore(LocalDate.now())) {
            throw new BusinessException("不能为过去的日期设置维护");
        }
        if (courtBlockMapper.countOverlap(court.getId(), block.getBlockDate(), block.getStartTime(), block.getEndTime()) > 0) {
            throw new BusinessException("该时段已有维护记录");
        }
        if (!bookingCourtMapper.findActiveConflicts(court.getId(), block.getBlockDate(),
                block.getStartTime(), block.getEndTime(), null).isEmpty()) {
            throw new BusinessException("该时段已有有效预约，无法设为维护");
        }
        if (courseMapper.countOccupying(court.getId(), block.getBlockDate(),
                block.getStartTime(), block.getEndTime()) > 0) {
            throw new BusinessException("该时段已排课，无法设为维护");
        }
        User operator = SecurityUtils.getCurrentUser();
        block.setCourtId(court.getId());
        block.setOperatorId(operator != null ? operator.getId() : null);
        block.setOperatorName(operator != null ? operator.getUsername() : null);
        block.setCreateTime(LocalDateTime.now());
        if (block.getReason() != null && block.getReason().length() > 200) {
            throw new BusinessException("原因不能超过200个字符");
        }
        courtBlockMapper.insert(block);
        return block;
    }

    @Override
    public void delete(Long id) {
        CourtBlock existing = courtBlockMapper.findById(id);
        if (existing == null) {
            throw new ResourceNotFoundException("维护时段不存在");
        }
        requireManagedCourt(existing.getCourtId());
        courtBlockMapper.deleteById(id);
    }

    private Court requireManagedCourt(Long courtId) {
        if (courtId == null) {
            throw new BusinessException("场地不能为空");
        }
        if (!SecurityUtils.isPresident() && !SecurityUtils.isVenueManager()) {
            throw new BusinessException("权限不足，仅管理员可执行此操作");
        }
        Court court = courtMapper.findById(courtId);
        if (court == null) {
            throw new ResourceNotFoundException("场地不存在");
        }
        if (SecurityUtils.isVenueManager()) {
            Long ownVenueId = SecurityUtils.getCurrentUserVenueId();
            if (ownVenueId == null || !ownVenueId.equals(court.getVenueId())) {
                throw new BusinessException("权限不足，只能管理自己场馆的场地");
            }
        }
        return court;
    }
}
