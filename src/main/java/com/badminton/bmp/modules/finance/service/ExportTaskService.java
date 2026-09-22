package com.badminton.bmp.modules.finance.service;

import com.badminton.bmp.common.util.ErrorMessageSanitizer;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.Data;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

import java.io.File;
import java.time.LocalDateTime;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;

/**
 * 导出任务管理服务
 * <p>
 * 优先使用 Redis 持久化任务状态，保障服务重启后任务状态可恢复。
 * 当 Redis 不可用时（未配置或连接失败），自动降级到内存存储，
 * 确保本地开发环境（无 Redis）正常运行。
 * </p>
 */
@Service
public class ExportTaskService {

    private static final Logger log = LoggerFactory.getLogger(ExportTaskService.class);

    /** Redis key 前缀 */
    private static final String REDIS_KEY_PREFIX = "bmp:export:task:";

    /** Redis TTL（任务最长保留时间 25 小时，比清理周期 24h 略长） */
    private static final long REDIS_TTL_HOURS = 25L;

    /**
     * 任务状态枚举
     */
    public enum TaskStatus {
        PENDING,    // 等待中
        PROCESSING, // 处理中
        COMPLETED,  // 已完成
        FAILED      // 失败
    }

    /**
     * 任务信息
     */
    @Data
    public static class TaskInfo {
        private String taskId;
        private TaskStatus status;
        private String filePath;
        private String errorMessage;
        private LocalDateTime createTime;
        private LocalDateTime completeTime;

        public TaskInfo() {}

        public TaskInfo(String taskId) {
            this.taskId = taskId;
            this.status = TaskStatus.PENDING;
            this.createTime = LocalDateTime.now();
        }
    }

    // 内存存储（Redis 不可用时的降级方案，或 Redis 可用时作为本地缓存减少网络调用）
    private final Map<String, TaskInfo> localTaskMap = new ConcurrentHashMap<>();

    // 可选注入：Redis 不可用（未配置）时为 null
    @Autowired(required = false)
    private StringRedisTemplate stringRedisTemplate;

    private final ObjectMapper objectMapper = new ObjectMapper().findAndRegisterModules();

    // ==================== 公开 API ====================

    /**
     * 创建导出任务（初始状态 PENDING）
     *
     * @return 任务ID
     */
    public String createTask() {
        String taskId = UUID.randomUUID().toString().replace("-", "");
        TaskInfo taskInfo = new TaskInfo(taskId);
        saveTask(taskInfo);
        return taskId;
    }

    /**
     * 修复 #13：创建导出任务并直接设置为 PROCESSING 状态，
     * 避免 createTask() + updateTaskStatus() 的两次 Redis 写入。
     *
     * @return 任务ID
     */
    public String createTaskAsProcessing() {
        String taskId = UUID.randomUUID().toString().replace("-", "");
        TaskInfo taskInfo = new TaskInfo(taskId);
        taskInfo.setStatus(TaskStatus.PROCESSING);
        saveTask(taskInfo);
        return taskId;
    }

    /**
     * 更新任务状态
     */
    public void updateTaskStatus(String taskId, TaskStatus status) {
        TaskInfo taskInfo = getTaskInternal(taskId);
        if (taskInfo != null) {
            taskInfo.setStatus(status);
            if (status == TaskStatus.COMPLETED || status == TaskStatus.FAILED) {
                taskInfo.setCompleteTime(LocalDateTime.now());
            }
            saveTask(taskInfo);
        }
    }

    /**
     * 设置任务文件路径
     */
    public void setTaskFilePath(String taskId, String filePath) {
        TaskInfo taskInfo = getTaskInternal(taskId);
        if (taskInfo != null) {
            taskInfo.setFilePath(filePath);
            saveTask(taskInfo);
        }
    }

    /**
     * 设置任务错误信息
     */
    public void setTaskError(String taskId, String errorMessage) {
        TaskInfo taskInfo = getTaskInternal(taskId);
        if (taskInfo != null) {
            taskInfo.setErrorMessage(ErrorMessageSanitizer.sanitize(errorMessage));
            taskInfo.setStatus(TaskStatus.FAILED);
            taskInfo.setCompleteTime(LocalDateTime.now());
            saveTask(taskInfo);
        }
    }

    /**
     * 获取任务信息
     */
    public TaskInfo getTask(String taskId) {
        return getTaskInternal(taskId);
    }

    /**
     * 清理过期任务（24小时），同时删除物理文件
     */
    public void cleanExpiredTasks() {
        LocalDateTime expireTime = LocalDateTime.now().minusHours(24);
        localTaskMap.entrySet().removeIf(entry -> {
            TaskInfo taskInfo = entry.getValue();
            boolean expired = false;
            if (taskInfo.getCompleteTime() != null && taskInfo.getCompleteTime().isBefore(expireTime)) {
                expired = true;
            } else if (taskInfo.getCreateTime().isBefore(expireTime) &&
                       taskInfo.getStatus() != TaskStatus.PROCESSING) {
                expired = true;
            }
            if (expired) {
                deleteExportFile(taskInfo);
            }
            return expired;
        });
        // Redis 侧由 TTL 自动清理，无需手动操作
    }

    /**
     * 修复 #3：下载完成后删除任务及其文件。
     * 优先从 Redis 读取 TaskInfo（防止服务重启后 localTaskMap 为空导致文件泄漏），
     * 再清理内存和 Redis 中的记录，最后删除物理文件。
     */
    public void removeTaskAndFile(String taskId) {
        // 优先从 Redis 获取完整 TaskInfo（包含 filePath），避免重启后内存缺失
        TaskInfo taskInfo = getTaskInternal(taskId);
        localTaskMap.remove(taskId);
        removeFromRedis(taskId);
        if (taskInfo != null) {
            deleteExportFile(taskInfo);
        }
    }

    // ==================== 私有方法 ====================

    /**
     * 保存任务：优先写 Redis，同时写内存缓存
     */
    private void saveTask(TaskInfo taskInfo) {
        // 写内存（降级保障）
        localTaskMap.put(taskInfo.getTaskId(), taskInfo);

        // 写 Redis（优先）
        if (stringRedisTemplate != null) {
            try {
                String json = objectMapper.writeValueAsString(taskInfo);
                stringRedisTemplate.opsForValue().set(
                        REDIS_KEY_PREFIX + taskInfo.getTaskId(),
                        json,
                        REDIS_TTL_HOURS,
                        TimeUnit.HOURS
                );
            } catch (Exception e) {
                log.warn("写入 Redis 任务状态失败，已降级到内存存储: taskId={}, error={}", taskInfo.getTaskId(), e.getMessage());
            }
        }
    }

    /**
     * 读取任务：优先读 Redis，降级到内存
     */
    private TaskInfo getTaskInternal(String taskId) {
        // 优先从 Redis 读（最新状态）
        if (stringRedisTemplate != null) {
            try {
                String json = stringRedisTemplate.opsForValue().get(REDIS_KEY_PREFIX + taskId);
                if (json != null) {
                    TaskInfo taskInfo = objectMapper.readValue(json, TaskInfo.class);
                    // 同步到本地内存（保持一致）
                    localTaskMap.put(taskId, taskInfo);
                    return taskInfo;
                }
            } catch (Exception e) {
                log.warn("从 Redis 读取任务状态失败，降级到内存: taskId={}, error={}", taskId, e.getMessage());
            }
        }

        // 降级：从本地内存读
        return localTaskMap.get(taskId);
    }

    /**
     * 从 Redis 删除任务记录
     */
    private void removeFromRedis(String taskId) {
        if (stringRedisTemplate != null) {
            try {
                stringRedisTemplate.delete(REDIS_KEY_PREFIX + taskId);
            } catch (Exception e) {
                log.warn("从 Redis 删除任务记录失败: taskId={}, error={}", taskId, e.getMessage());
            }
        }
    }

    private void deleteExportFile(TaskInfo taskInfo) {
        if (taskInfo.getFilePath() != null) {
            File file = new File(taskInfo.getFilePath());
            if (file.exists()) {
                if (file.delete()) {
                    log.info("已删除导出文件: {}", file.getAbsolutePath());
                } else {
                    log.warn("导出文件删除失败: {}", file.getAbsolutePath());
                }
            }
        }
    }
}
