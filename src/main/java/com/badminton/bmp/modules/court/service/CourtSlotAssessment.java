package com.badminton.bmp.modules.court.service;

import java.math.BigDecimal;

/**
 * 某一场地在指定时段的可订结论。金额字段只转述场地配置，不在这里计算订单总价。
 */
public class CourtSlotAssessment {

    private String unavailableReason;
    private String unavailableReasonText;
    private String occupancyHint;
    private boolean availableForPackage;
    private boolean availableForShared;
    private boolean scheduleConfigured;
    private int capacity;
    private int sharedPlayers;
    private int remainingSharedPlayers;
    private BigDecimal packagePricePerHour;
    private BigDecimal sharedPricePerHour;
    private BigDecimal sharedPricePerTime;
    private BigDecimal pricePerHour;
    private boolean enablePackageHour;
    private boolean enableSharedHour;
    private boolean enableSharedTime;

    public boolean isAvailable() {
        return availableForPackage || availableForShared;
    }

    public String getUnavailableReason() {
        return unavailableReason;
    }

    public void setUnavailableReason(String unavailableReason) {
        this.unavailableReason = unavailableReason;
    }

    public String getUnavailableReasonText() {
        return unavailableReasonText;
    }

    public void setUnavailableReasonText(String unavailableReasonText) {
        this.unavailableReasonText = unavailableReasonText;
    }

    public String getOccupancyHint() {
        return occupancyHint;
    }

    public void setOccupancyHint(String occupancyHint) {
        this.occupancyHint = occupancyHint;
    }

    public boolean isAvailableForPackage() {
        return availableForPackage;
    }

    public void setAvailableForPackage(boolean availableForPackage) {
        this.availableForPackage = availableForPackage;
    }

    public boolean isAvailableForShared() {
        return availableForShared;
    }

    public void setAvailableForShared(boolean availableForShared) {
        this.availableForShared = availableForShared;
    }

    public boolean isScheduleConfigured() {
        return scheduleConfigured;
    }

    public void setScheduleConfigured(boolean scheduleConfigured) {
        this.scheduleConfigured = scheduleConfigured;
    }

    public int getCapacity() {
        return capacity;
    }

    public void setCapacity(int capacity) {
        this.capacity = capacity;
    }

    public int getSharedPlayers() {
        return sharedPlayers;
    }

    public void setSharedPlayers(int sharedPlayers) {
        this.sharedPlayers = sharedPlayers;
    }

    public int getRemainingSharedPlayers() {
        return remainingSharedPlayers;
    }

    public void setRemainingSharedPlayers(int remainingSharedPlayers) {
        this.remainingSharedPlayers = remainingSharedPlayers;
    }

    public BigDecimal getPackagePricePerHour() {
        return packagePricePerHour;
    }

    public void setPackagePricePerHour(BigDecimal packagePricePerHour) {
        this.packagePricePerHour = packagePricePerHour;
    }

    public BigDecimal getSharedPricePerHour() {
        return sharedPricePerHour;
    }

    public void setSharedPricePerHour(BigDecimal sharedPricePerHour) {
        this.sharedPricePerHour = sharedPricePerHour;
    }

    public BigDecimal getSharedPricePerTime() {
        return sharedPricePerTime;
    }

    public void setSharedPricePerTime(BigDecimal sharedPricePerTime) {
        this.sharedPricePerTime = sharedPricePerTime;
    }

    public BigDecimal getPricePerHour() {
        return pricePerHour;
    }

    public void setPricePerHour(BigDecimal pricePerHour) {
        this.pricePerHour = pricePerHour;
    }

    public boolean isEnablePackageHour() {
        return enablePackageHour;
    }

    public void setEnablePackageHour(boolean enablePackageHour) {
        this.enablePackageHour = enablePackageHour;
    }

    public boolean isEnableSharedHour() {
        return enableSharedHour;
    }

    public void setEnableSharedHour(boolean enableSharedHour) {
        this.enableSharedHour = enableSharedHour;
    }

    public boolean isEnableSharedTime() {
        return enableSharedTime;
    }

    public void setEnableSharedTime(boolean enableSharedTime) {
        this.enableSharedTime = enableSharedTime;
    }
}
