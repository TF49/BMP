package com.badminton.bmp.modules.agent.client.impl;

import com.badminton.bmp.common.exception.BusinessException;
import com.badminton.bmp.common.exception.ServiceUnavailableException;
import com.badminton.bmp.modules.agent.client.AgentServiceClient;
import com.badminton.bmp.modules.agent.config.AgentProperties;
import com.badminton.bmp.modules.agent.enums.AgentType;
import com.badminton.bmp.modules.agent.security.AgentContext;
import com.badminton.bmp.modules.agent.security.AgentContextSigner;
import com.badminton.bmp.modules.agent.support.AgentServiceCircuitBreaker;
import com.badminton.bmp.modules.agent.vo.AgentResponseVO;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.client.RestClientResponseException;

import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 基于 {@link RestClient} 的 FastAPI 客户端实现。
 *
 * <p>连接与读取超时、基础地址均来自配置。上下文经 HMAC 签名后通过
 * {@code X-Agent-Context-Token} 头透传；网络瞬时错误统一转为 503（可重试），
 * 不向上层暴露供应商原始堆栈。</p>
 */
@Component
public class RestAgentServiceClient implements AgentServiceClient {

    private static final Logger log = LoggerFactory.getLogger(RestAgentServiceClient.class);
    private static final String PROCESS_PATH = "/api/v1/agent/process";
    private static final String CONTEXT_TOKEN_HEADER = "X-Agent-Context-Token";
    private static final String TRACE_HEADER = "X-Agent-Trace-Id";

    private final AgentContextSigner signer;
    private final AgentServiceCircuitBreaker circuitBreaker;
    private final RestClient restClient;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public RestAgentServiceClient(AgentProperties properties, AgentContextSigner signer,
                                  AgentServiceCircuitBreaker circuitBreaker) {
        this.signer = signer;
        this.circuitBreaker = circuitBreaker;
        java.net.http.HttpClient httpClient = java.net.http.HttpClient.newBuilder()
                // 强制 HTTP/1.1：JDK HttpClient 默认 HTTP/2，对明文服务会发起 h2c 升级
                // （Upgrade: h2c + HTTP2-Settings），并在协商完成前挂起 chunked 请求体；
                // uvicorn 仅支持 HTTP/1.1 且忽略升级，导致请求体丢失、FastAPI 报“body 缺失”而返回 400。
                .version(java.net.http.HttpClient.Version.HTTP_1_1)
                .connectTimeout(java.time.Duration.ofMillis(properties.getConnectTimeoutMs()))
                .build();
        org.springframework.http.client.JdkClientHttpRequestFactory factory =
                new org.springframework.http.client.JdkClientHttpRequestFactory(httpClient);
        factory.setReadTimeout(java.time.Duration.ofMillis(properties.getReadTimeoutMs()));

        this.restClient = RestClient.builder()
                .baseUrl(properties.getFastapiBaseUrl())
                .requestFactory(factory)
                .build();
    }

    @Override
    public AgentResponseVO process(String conversationId, AgentType agentType, String content,
                                   String messageId, AgentContext context) {
        Map<String, Object> body = buildBody(conversationId, agentType, content, messageId, null);
        return executeProcess(conversationId, body, context);
    }

    @Override
    public AgentResponseVO processAction(String conversationId, AgentType agentType,
                                         String actionId, String decision, String remark,
                                         String messageId, AgentContext context) {
        String trimmedRemark = (remark != null && !remark.isBlank()) ? remark.trim() : null;
        String content = ("confirm".equalsIgnoreCase(decision) ? "确认" : "取消")
                + (trimmedRemark != null ? " " + trimmedRemark : "");
        Map<String, Object> action = new LinkedHashMap<>();
        action.put("action_id", actionId);
        action.put("decision", decision.toLowerCase());
        if (trimmedRemark != null) {
            action.put("remark", trimmedRemark);
        }
        Map<String, Object> body = buildBody(conversationId, agentType, content, messageId, action);
        return executeProcess(conversationId, body, context);
    }

    private AgentResponseVO executeProcess(String conversationId, Map<String, Object> body, AgentContext context) {
        if (!circuitBreaker.allowRequest()) {
            // 熔断打开：快速失败并静态降级，不再打通下游，避免拖垮主服务。
            log.warn("Agent 熔断已打开，快速失败, traceId={}", context.traceId());
            throw new ServiceUnavailableException("智能助手繁忙，请稍后重试");
        }
        String token = signer.sign(context);

        JsonNode root;
        try {
            root = restClient.post()
                    .uri(PROCESS_PATH)
                    .contentType(MediaType.APPLICATION_JSON)
                    .header(CONTEXT_TOKEN_HEADER, token)
                    .header(TRACE_HEADER, context.traceId())
                    .body(body)
                    .retrieve()
                    .body(JsonNode.class);
        } catch (RestClientResponseException e) {
            int status = e.getStatusCode().value();
            if (e.getStatusCode().is4xxClientError()) {
                // 4xx 为客户端/业务状态拒绝（如 409 动作冲突、400 参数校验、403 越权），不计入熔断故障。
                String message = extractErrorMessage(e.getResponseBodyAsString(), status);
                log.info("FastAPI 返回业务状态码 {}, traceId={}: {}", status, context.traceId(), message);
                throw new BusinessException(status, message);
            }
            circuitBreaker.recordFailure();
            log.warn("调用 FastAPI 返回 5xx ({}), traceId={}: {}", status, context.traceId(), e.getMessage());
            throw new ServiceUnavailableException("智能助手暂时不可用，请稍后重试");
        } catch (RestClientException e) {
            // 连接失败、超时等网络错误，统一降级为可重试的服务不可用，避免暴露内部细节。
            circuitBreaker.recordFailure();
            log.warn("调用 FastAPI 失败, traceId={}: {}", context.traceId(), e.getMessage());
            throw new ServiceUnavailableException("智能助手暂时不可用，请稍后重试");
        }

        try {
            AgentResponseVO vo = mapResponse(conversationId, context.traceId(), root);
            circuitBreaker.recordSuccess();
            return vo;
        } catch (ServiceUnavailableException e) {
            circuitBreaker.recordFailure();
            throw e;
        }
    }

    private String extractErrorMessage(String responseBody, int status) {
        if (responseBody != null && !responseBody.isBlank()) {
            try {
                JsonNode node = objectMapper.readTree(responseBody);
                String msg = text(node, "message");
                if (msg != null && !msg.isBlank()) {
                    return msg;
                }
            } catch (Exception ignored) {
                // 忽略解析异常，回退到状态码默认提示
            }
        }
        return switch (status) {
            case 400 -> "请求参数不合法";
            case 401 -> "会话认证已失效，请重新发起";
            case 403 -> "无权执行当前操作";
            case 409 -> "当前动作已处理或已失效，请勿重复提交";
            case 429 -> "请求过于频繁，请稍后重试";
            default -> "智能助手请求被拒绝";
        };
    }

    private Map<String, Object> buildBody(String conversationId, AgentType agentType,
                                          String content, String messageId,
                                          Map<String, Object> action) {
        Map<String, Object> message = new LinkedHashMap<>();
        message.put("content", content);
        if (messageId != null && !messageId.isBlank()) {
            message.put("message_id", messageId);
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("conversation_id", conversationId);
        // Python 侧 AgentType 使用小写字符串枚举值。
        body.put("agent_type", agentType.name().toLowerCase());
        body.put("message", message);
        if (action != null && !action.isEmpty()) {
            body.put("action", action);
        }
        return body;
    }

    private AgentResponseVO mapResponse(String conversationId, String traceId, JsonNode root) {
        if (root == null) {
            throw new ServiceUnavailableException("智能助手暂时不可用，请稍后重试");
        }
        JsonNode data = root.get("data");
        if (data == null || data.isNull()) {
            log.warn("FastAPI 返回空 data, traceId={}", traceId);
            throw new ServiceUnavailableException("智能助手暂时不可用，请稍后重试");
        }

        AgentResponseVO vo = new AgentResponseVO();
        vo.setConversationId(conversationId);
        vo.setTraceId(traceId);
        vo.setResponse(text(data, "response"));
        String type = text(data, "type");
        vo.setType(type != null ? type : "text");
        vo.setRequiresAction(data.path("requires_action").asBoolean(false));
        vo.setActions(toMapList(data.get("actions")));
        vo.setReferences(toMapList(data.get("references")));
        return vo;
    }

    private static String text(JsonNode node, String field) {
        JsonNode value = node.get(field);
        return (value == null || value.isNull()) ? null : value.asText();
    }

    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> toMapList(JsonNode node) {
        List<Map<String, Object>> result = new java.util.ArrayList<>();
        if (node == null || !node.isArray()) {
            return result;
        }
        for (JsonNode item : node) {
            if (item != null && item.isObject()) {
                result.add(new HashMap<>(objectMapper.convertValue(item, Map.class)));
            }
        }
        return result;
    }

    @Override
    public void deleteConversation(String conversationId, AgentContext context) {
        if (!circuitBreaker.allowRequest()) {
            log.warn("Agent 熔断已打开，快速失败, traceId={}", context.traceId());
            throw new ServiceUnavailableException("智能助手繁忙，请稍后重试");
        }
        String token = signer.sign(context);
        try {
            restClient.delete()
                    .uri("/api/v1/agent/conversations/{id}", conversationId)
                    .header(CONTEXT_TOKEN_HEADER, token)
                    .header(TRACE_HEADER, context.traceId())
                    .retrieve()
                    .toBodilessEntity();
            circuitBreaker.recordSuccess();
        } catch (RestClientResponseException e) {
            if (e.getStatusCode().is4xxClientError()) {
                log.info("删除 FastAPI 会话返回 {}, conversationId={}, traceId={}",
                        e.getStatusCode().value(), conversationId, context.traceId());
                return;
            }
            circuitBreaker.recordFailure();
            log.warn("删除 FastAPI 会话失败, conversationId={}, traceId={}: {}", conversationId, context.traceId(), e.getMessage());
        } catch (RestClientException e) {
            circuitBreaker.recordFailure();
            log.warn("删除 FastAPI 会话失败, conversationId={}, traceId={}: {}", conversationId, context.traceId(), e.getMessage());
        }
    }
}
