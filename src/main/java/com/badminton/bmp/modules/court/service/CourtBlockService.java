package com.badminton.bmp.modules.court.service;

import com.badminton.bmp.modules.court.entity.CourtBlock;

import java.time.LocalDate;
import java.util.List;

public interface CourtBlockService {

    List<CourtBlock> list(Long courtId, LocalDate fromDate, LocalDate toDate);

    CourtBlock add(CourtBlock block);

    void delete(Long id);
}
