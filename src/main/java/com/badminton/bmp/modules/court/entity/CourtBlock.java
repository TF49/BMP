package com.badminton.bmp.modules.court.entity;

import com.fasterxml.jackson.annotation.JsonFormat;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;
import lombok.Data;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.LocalTime;

@Data
public class CourtBlock {
    private Long id;

    @NotNull(message = "场地不能为空")
    private Long courtId;

    @NotNull(message = "日期不能为空")
    private LocalDate blockDate;

    @NotNull(message = "开始时间不能为空")
    private LocalTime startTime;

    @NotNull(message = "结束时间不能为空")
    private LocalTime endTime;

    @Size(max = 200, message = "原因不能超过200个字符")
    private String reason;

    private Long operatorId;
    private String operatorName;

    @JsonFormat(pattern = "yyyy-MM-dd HH:mm:ss")
    private LocalDateTime createTime;
}
