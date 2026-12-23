package com.badminton.bmp.modules.agent.dto;

import java.util.ArrayList;
import java.util.List;

/**
 * 某个可订时间窗，以及该窗口内仍可预约的场地。
 */
public class AgentFreeWindowDTO {

    private String date;
    private String startTime;
    private String endTime;
    private List<AgentCourtAvailabilityDTO> courts = new ArrayList<>();

    public AgentFreeWindowDTO() {
    }

    public AgentFreeWindowDTO(String date, String startTime, String endTime, List<AgentCourtAvailabilityDTO> courts) {
        this.date = date;
        this.startTime = startTime;
        this.endTime = endTime;
        this.courts = courts != null ? courts : new ArrayList<>();
    }

    public String getDate() {
        return date;
    }

    public void setDate(String date) {
        this.date = date;
    }

    public String getStartTime() {
        return startTime;
    }

    public void setStartTime(String startTime) {
        this.startTime = startTime;
    }

    public String getEndTime() {
        return endTime;
    }

    public void setEndTime(String endTime) {
        this.endTime = endTime;
    }

    public List<AgentCourtAvailabilityDTO> getCourts() {
        return courts;
    }

    public void setCourts(List<AgentCourtAvailabilityDTO> courts) {
        this.courts = courts;
    }
}
