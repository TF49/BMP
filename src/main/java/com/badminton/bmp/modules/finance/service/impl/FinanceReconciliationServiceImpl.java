package com.badminton.bmp.modules.finance.service.impl;

import com.badminton.bmp.modules.finance.mapper.FinanceMapper;
import com.badminton.bmp.modules.finance.service.FinanceAuditService;
import com.badminton.bmp.modules.finance.service.FinanceReconciliationService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.time.LocalDateTime;
import java.util.*;

/**
 * 财务对账服务实现
 */
@Service
public class FinanceReconciliationServiceImpl implements FinanceReconciliationService {

    // 修复 #14：统一类级 Logger 声明，避免 catch 块中重复通过 LoggerFactory 动态获取
    private static final Logger log = LoggerFactory.getLogger(FinanceReconciliationServiceImpl.class);

    @Autowired
    private JdbcTemplate jdbcTemplate;

    @Autowired
    private FinanceMapper financeMapper;

    @Autowired
    private FinanceAuditService financeAuditService;

    @Override
    public Map<String, Object> performFullReconciliation() {
        Map<String, Object> result = new HashMap<>();
        result.put("reconciliationTime", LocalDateTime.now());

        // 修复 #6：全面对账调用内部对账逻辑，不触发各分模块的独立审计日志写入，
        // 避免单次全面对账写入 7 条（6条分模块+1条FULL）重复日志
        result.put("bookingReconciliation", doReconcileBookingFinance());
        result.put("courseReconciliation", doReconcileCourseFinance());
        result.put("equipmentReconciliation", doReconcileEquipmentFinance());
        result.put("tournamentReconciliation", doReconcileTournamentFinance());
        result.put("stringingReconciliation", doReconcileStringingFinance());
        result.put("rechargeReconciliation", doReconcileRechargeFinance());

        // 计算总体对账结果
        boolean allPassed = true;
        List<String> issues = new ArrayList<>();

        for (Map.Entry<String, Object> entry : result.entrySet()) {
            if (entry.getValue() instanceof Map) {
                @SuppressWarnings("unchecked")
                Map<String, Object> moduleResult = (Map<String, Object>) entry.getValue();
                if (!(Boolean) moduleResult.getOrDefault("passed", false)) {
                    allPassed = false;
                    issues.add(entry.getKey() + ": " + moduleResult.get("message"));
                }
            }
        }

        result.put("overallPassed", allPassed);
        result.put("issues", issues);

        // 仅记录 1 条 FULL 对账审计日志
        logReconciliationSafe("FULL", result);

        return result;
    }

    @Override
    public Map<String, Object> reconcileBookingFinance() {
        Map<String, Object> result = doReconcileBookingFinance();
        logReconciliationSafe("BOOKING", result);
        return result;
    }

    private Map<String, Object> doReconcileBookingFinance() {
        Map<String, Object> result = new HashMap<>();

        try {
            // 查询已支付的场地预约净金额（已支付金额 - 退款金额）
            // payment_status=1 表示已支付，cancel_fee 为取消手续费（扣除后为实际退款额）
            String sql = "SELECT COUNT(*) as paid_count, " +
                        "SUM(order_amount - IFNULL(cancel_fee, 0)) as net_amount " +
                        "FROM biz_booking WHERE payment_status = 1 AND del_flag = 0";
            Map<String, Object> bookingData = jdbcTemplate.queryForMap(sql);

            // 查询财务净额：AUTO来源的BOOKING收入 - 退款支出（两者均可能存在）
            String financeSql = "SELECT " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN amount ELSE -amount END) as net_amount, " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN 1 ELSE 0 END) as income_count " +
                               "FROM biz_finance WHERE business_type = 'BOOKING' " +
                               "AND record_source = 'AUTO' AND del_flag = 0";
            Map<String, Object> financeData = jdbcTemplate.queryForMap(financeSql);

            long paidCount = ((Number) bookingData.get("paid_count")).longValue();
            BigDecimal businessNetAmount = bookingData.get("net_amount") != null
                    ? new BigDecimal(bookingData.get("net_amount").toString()) : BigDecimal.ZERO;

            long financeIncomeCount = financeData.get("income_count") != null
                    ? ((Number) financeData.get("income_count")).longValue() : 0L;
            BigDecimal financeNetAmount = financeData.get("net_amount") != null
                    ? new BigDecimal(financeData.get("net_amount").toString()) : BigDecimal.ZERO;

            boolean countMatched = paidCount == financeIncomeCount;
            boolean amountMatched = businessNetAmount.compareTo(financeNetAmount) == 0;

            result.put("moduleName", "场地预约");
            result.put("paidRecordCount", paidCount);
            result.put("financeRecordCount", financeIncomeCount);
            result.put("businessTotalAmount", businessNetAmount);
            result.put("financeTotalAmount", financeNetAmount);
            result.put("countMatched", countMatched);
            result.put("amountMatched", amountMatched);
            result.put("passed", countMatched && amountMatched);

            if (!countMatched) {
                result.put("message", "记录数量不匹配：业务记录" + paidCount + "条，财务记录" + financeIncomeCount + "条");
            } else if (!amountMatched) {
                result.put("message", "净金额不匹配：业务净金额" + businessNetAmount + "，财务净金额" + financeNetAmount);
            } else {
                result.put("message", "对账通过");
            }

        } catch (Exception e) {
            log.error("执行场地预约对账异常", e);
            result.put("passed", false);
            result.put("message", "对账失败，请稍后重试");
        }

        return result;
    }

    @Override
    public Map<String, Object> reconcileCourseFinance() {
        Map<String, Object> result = doReconcileCourseFinance();
        logReconciliationSafe("COURSE", result);
        return result;
    }

    private Map<String, Object> doReconcileCourseFinance() {
        Map<String, Object> result = new HashMap<>();

        try {
            // 课程预约净金额（已支付）
            String sql = "SELECT COUNT(*) as paid_count, SUM(order_amount) as net_amount " +
                        "FROM biz_course_booking WHERE payment_status = 1 AND del_flag = 0";
            Map<String, Object> bookingData = jdbcTemplate.queryForMap(sql);

            // 财务净额（收入 - 退款支出）
            String financeSql = "SELECT " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN amount ELSE -amount END) as net_amount, " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN 1 ELSE 0 END) as income_count " +
                               "FROM biz_finance WHERE business_type = 'COURSE' " +
                               "AND record_source = 'AUTO' AND del_flag = 0";
            Map<String, Object> financeData = jdbcTemplate.queryForMap(financeSql);

            long paidCount = ((Number) bookingData.get("paid_count")).longValue();
            BigDecimal businessNetAmount = bookingData.get("net_amount") != null
                    ? new BigDecimal(bookingData.get("net_amount").toString()) : BigDecimal.ZERO;

            long financeIncomeCount = financeData.get("income_count") != null
                    ? ((Number) financeData.get("income_count")).longValue() : 0L;
            BigDecimal financeNetAmount = financeData.get("net_amount") != null
                    ? new BigDecimal(financeData.get("net_amount").toString()) : BigDecimal.ZERO;

            boolean countMatched = paidCount == financeIncomeCount;
            boolean amountMatched = businessNetAmount.compareTo(financeNetAmount) == 0;

            result.put("moduleName", "课程预约");
            result.put("paidRecordCount", paidCount);
            result.put("financeRecordCount", financeIncomeCount);
            result.put("businessTotalAmount", businessNetAmount);
            result.put("financeTotalAmount", financeNetAmount);
            result.put("countMatched", countMatched);
            result.put("amountMatched", amountMatched);
            result.put("passed", countMatched && amountMatched);

            if (!countMatched) {
                result.put("message", "记录数量不匹配：业务记录" + paidCount + "条，财务记录" + financeIncomeCount + "条");
            } else if (!amountMatched) {
                result.put("message", "净金额不匹配：业务净金额" + businessNetAmount + "，财务净金额" + financeNetAmount);
            } else {
                result.put("message", "对账通过");
            }

        } catch (Exception e) {
            log.error("执行课程预约对账异常", e);
            result.put("passed", false);
            result.put("message", "对账失败，请稍后重试");
        }

        return result;
    }

    @Override
    public Map<String, Object> reconcileEquipmentFinance() {
        Map<String, Object> result = doReconcileEquipmentFinance();
        logReconciliationSafe("EQUIPMENT", result);
        return result;
    }

    private Map<String, Object> doReconcileEquipmentFinance() {
        Map<String, Object> result = new HashMap<>();

        try {
            // 器材租借净金额（已支付）
            String sql = "SELECT COUNT(*) as paid_count, SUM(rental_amount) as net_amount " +
                        "FROM biz_equipment_rental WHERE payment_status = 1 AND del_flag = 0";
            Map<String, Object> rentalData = jdbcTemplate.queryForMap(sql);

            // 财务净额（收入 - 退款支出）
            String financeSql = "SELECT " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN amount ELSE -amount END) as net_amount, " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN 1 ELSE 0 END) as income_count " +
                               "FROM biz_finance WHERE business_type = 'EQUIPMENT' " +
                               "AND record_source = 'AUTO' AND del_flag = 0";
            Map<String, Object> financeData = jdbcTemplate.queryForMap(financeSql);

            long paidCount = ((Number) rentalData.get("paid_count")).longValue();
            BigDecimal businessNetAmount = rentalData.get("net_amount") != null
                    ? new BigDecimal(rentalData.get("net_amount").toString()) : BigDecimal.ZERO;

            long financeIncomeCount = financeData.get("income_count") != null
                    ? ((Number) financeData.get("income_count")).longValue() : 0L;
            BigDecimal financeNetAmount = financeData.get("net_amount") != null
                    ? new BigDecimal(financeData.get("net_amount").toString()) : BigDecimal.ZERO;

            boolean countMatched = paidCount == financeIncomeCount;
            boolean amountMatched = businessNetAmount.compareTo(financeNetAmount) == 0;

            result.put("moduleName", "器材租借");
            result.put("paidRecordCount", paidCount);
            result.put("financeRecordCount", financeIncomeCount);
            result.put("businessTotalAmount", businessNetAmount);
            result.put("financeTotalAmount", financeNetAmount);
            result.put("countMatched", countMatched);
            result.put("amountMatched", amountMatched);
            result.put("passed", countMatched && amountMatched);

            if (!countMatched) {
                result.put("message", "记录数量不匹配：业务记录" + paidCount + "条，财务记录" + financeIncomeCount + "条");
            } else if (!amountMatched) {
                result.put("message", "净金额不匹配：业务净金额" + businessNetAmount + "，财务净金额" + financeNetAmount);
            } else {
                result.put("message", "对账通过");
            }

        } catch (Exception e) {
            log.error("执行器材租借对账异常", e);
            result.put("passed", false);
            result.put("message", "对账失败，请稍后重试");
        }

        return result;
    }

    @Override
    public Map<String, Object> reconcileTournamentFinance() {
        Map<String, Object> result = doReconcileTournamentFinance();
        logReconciliationSafe("TOURNAMENT", result);
        return result;
    }

    private Map<String, Object> doReconcileTournamentFinance() {
        Map<String, Object> result = new HashMap<>();

        try {
            // 赛事报名净金额（已支付）
            String sql = "SELECT COUNT(*) as paid_count, SUM(entry_fee) as net_amount " +
                        "FROM biz_tournament_registration WHERE payment_status = 1 AND del_flag = 0";
            Map<String, Object> registrationData = jdbcTemplate.queryForMap(sql);

            // 财务净额（收入 - 退款支出）
            String financeSql = "SELECT " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN amount ELSE -amount END) as net_amount, " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN 1 ELSE 0 END) as income_count " +
                               "FROM biz_finance WHERE business_type = 'TOURNAMENT' " +
                               "AND record_source = 'AUTO' AND del_flag = 0";
            Map<String, Object> financeData = jdbcTemplate.queryForMap(financeSql);

            long paidCount = ((Number) registrationData.get("paid_count")).longValue();
            BigDecimal businessNetAmount = registrationData.get("net_amount") != null
                    ? new BigDecimal(registrationData.get("net_amount").toString()) : BigDecimal.ZERO;

            long financeIncomeCount = financeData.get("income_count") != null
                    ? ((Number) financeData.get("income_count")).longValue() : 0L;
            BigDecimal financeNetAmount = financeData.get("net_amount") != null
                    ? new BigDecimal(financeData.get("net_amount").toString()) : BigDecimal.ZERO;

            boolean countMatched = paidCount == financeIncomeCount;
            boolean amountMatched = businessNetAmount.compareTo(financeNetAmount) == 0;

            result.put("moduleName", "赛事报名");
            result.put("paidRecordCount", paidCount);
            result.put("financeRecordCount", financeIncomeCount);
            result.put("businessTotalAmount", businessNetAmount);
            result.put("financeTotalAmount", financeNetAmount);
            result.put("countMatched", countMatched);
            result.put("amountMatched", amountMatched);
            result.put("passed", countMatched && amountMatched);

            if (!countMatched) {
                result.put("message", "记录数量不匹配：业务记录" + paidCount + "条，财务记录" + financeIncomeCount + "条");
            } else if (!amountMatched) {
                result.put("message", "净金额不匹配：业务净金额" + businessNetAmount + "，财务净金额" + financeNetAmount);
            } else {
                result.put("message", "对账通过");
            }

        } catch (Exception e) {
            log.error("执行赛事报名对账异常", e);
            result.put("passed", false);
            result.put("message", "对账失败，请稍后重试");
        }

        return result;
    }

    @Override
    public Map<String, Object> reconcileStringingFinance() {
        Map<String, Object> result = doReconcileStringingFinance();
        logReconciliationSafe("STRINGING", result);
        return result;
    }

    private Map<String, Object> doReconcileStringingFinance() {
        Map<String, Object> result = new HashMap<>();

        try {
            // 穿线服务净金额（已支付）
            String sql = "SELECT COUNT(*) as paid_count, SUM(service_price) as net_amount " +
                        "FROM biz_stringing_service WHERE payment_status = 1 AND del_flag = 0";
            Map<String, Object> serviceData = jdbcTemplate.queryForMap(sql);

            // 财务净额（收入 - 退款支出）
            String financeSql = "SELECT " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN amount ELSE -amount END) as net_amount, " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN 1 ELSE 0 END) as income_count " +
                               "FROM biz_finance WHERE business_type = 'STRINGING' " +
                               "AND record_source = 'AUTO' AND del_flag = 0";
            Map<String, Object> financeData = jdbcTemplate.queryForMap(financeSql);

            long paidCount = ((Number) serviceData.get("paid_count")).longValue();
            BigDecimal businessNetAmount = serviceData.get("net_amount") != null
                    ? new BigDecimal(serviceData.get("net_amount").toString()) : BigDecimal.ZERO;

            long financeIncomeCount = financeData.get("income_count") != null
                    ? ((Number) financeData.get("income_count")).longValue() : 0L;
            BigDecimal financeNetAmount = financeData.get("net_amount") != null
                    ? new BigDecimal(financeData.get("net_amount").toString()) : BigDecimal.ZERO;

            boolean countMatched = paidCount == financeIncomeCount;
            boolean amountMatched = businessNetAmount.compareTo(financeNetAmount) == 0;

            result.put("moduleName", "穿线服务");
            result.put("paidRecordCount", paidCount);
            result.put("financeRecordCount", financeIncomeCount);
            result.put("businessTotalAmount", businessNetAmount);
            result.put("financeTotalAmount", financeNetAmount);
            result.put("countMatched", countMatched);
            result.put("amountMatched", amountMatched);
            result.put("passed", countMatched && amountMatched);

            if (!countMatched) {
                result.put("message", "记录数量不匹配：业务记录" + paidCount + "条，财务记录" + financeIncomeCount + "条");
            } else if (!amountMatched) {
                result.put("message", "净金额不匹配：业务净金额" + businessNetAmount + "，财务净金额" + financeNetAmount);
            } else {
                result.put("message", "对账通过");
            }

        } catch (Exception e) {
            log.error("执行穿线服务对账异常", e);
            result.put("passed", false);
            result.put("message", "对账失败，请稍后重试");
        }

        return result;
    }

    @Override
    public Map<String, Object> reconcileRechargeFinance() {
        Map<String, Object> result = doReconcileRechargeFinance();
        logReconciliationSafe("RECHARGE", result);
        return result;
    }

    private Map<String, Object> doReconcileRechargeFinance() {
        Map<String, Object> result = new HashMap<>();

        try {
            // 充值记录：biz_recharge_record 表无 del_flag，每条记录即代表一次成功充值
            String sql = "SELECT COUNT(*) as recharge_count, SUM(recharge_amount) as total_amount " +
                        "FROM biz_recharge_record";
            Map<String, Object> rechargeData = jdbcTemplate.queryForMap(sql);

            // 财务净额（充值收入 - 退款支出）
            String financeSql = "SELECT " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN amount ELSE -amount END) as net_amount, " +
                               "SUM(CASE WHEN income_expense_type = 1 THEN 1 ELSE 0 END) as income_count " +
                               "FROM biz_finance WHERE business_type = 'RECHARGE' " +
                               "AND record_source = 'AUTO' AND del_flag = 0";
            Map<String, Object> financeData = jdbcTemplate.queryForMap(financeSql);

            long rechargeCount = ((Number) rechargeData.get("recharge_count")).longValue();
            BigDecimal totalAmount = rechargeData.get("total_amount") != null
                    ? new BigDecimal(rechargeData.get("total_amount").toString()) : BigDecimal.ZERO;

            long financeIncomeCount = financeData.get("income_count") != null
                    ? ((Number) financeData.get("income_count")).longValue() : 0L;
            BigDecimal financeNetAmount = financeData.get("net_amount") != null
                    ? new BigDecimal(financeData.get("net_amount").toString()) : BigDecimal.ZERO;

            boolean countMatched = rechargeCount == financeIncomeCount;
            boolean amountMatched = totalAmount.compareTo(financeNetAmount) == 0;

            result.put("moduleName", "会员充值");
            result.put("paidRecordCount", rechargeCount);
            result.put("financeRecordCount", financeIncomeCount);
            result.put("businessTotalAmount", totalAmount);
            result.put("financeTotalAmount", financeNetAmount);
            result.put("countMatched", countMatched);
            result.put("amountMatched", amountMatched);
            result.put("passed", countMatched && amountMatched);

            if (!countMatched) {
                result.put("message", "记录数量不匹配：业务记录" + rechargeCount + "条，财务记录" + financeIncomeCount + "条");
            } else if (!amountMatched) {
                result.put("message", "净金额不匹配：业务充值总额" + totalAmount + "，财务净金额" + financeNetAmount);
            } else {
                result.put("message", "对账通过");
            }

        } catch (Exception e) {
            log.error("执行会员充值对账异常", e);
            result.put("passed", false);
            result.put("message", "对账失败，请稍后重试");
        }

        return result;
    }

    /**
     * 安全记录对账审计日志（异常隔离，不影响主对账流程）
     */
    private void logReconciliationSafe(String moduleType, Map<String, Object> result) {
        try {
            financeAuditService.logReconciliation(moduleType, result);
        } catch (Exception e) {
            log.error("记录{}对账审计日志失败", moduleType, e);
        }
    }
}
