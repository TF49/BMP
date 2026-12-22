package com.badminton.bmp.modules.agent.client;

import com.badminton.bmp.modules.agent.enums.AgentType;
import com.badminton.bmp.modules.agent.security.AgentContext;
import com.badminton.bmp.modules.agent.vo.AgentResponseVO;

/**
 * FastAPI Agent 服务客户端。负责签名上下文透传与响应解析，屏蔽底层 HTTP 细节。
 */
public interface AgentServiceClient {

    /**
     * 调用 FastAPI 处理一条用户消息。
     *
     * @param conversationId 会话 ID
     * @param agentType      Agent 类型
     * @param content        用户消息内容
     * @param messageId      客户端消息 ID，可为 null
     * @param context        已签发的短期用户上下文（客户端负责签名透传）
     * @return Agent 处理结果视图
     */
    AgentResponseVO process(String conversationId, AgentType agentType, String content,
                            String messageId, AgentContext context);

    /**
     * 向 FastAPI 提交结构化的待确认动作决策（confirm / reject）。
     *
     * @param conversationId 会话 ID
     * @param agentType      Agent 类型
     * @param actionId       待确认动作唯一标识
     * @param decision       动作决策（{@code confirm} 或 {@code reject}）
     * @param remark         可选备注
     * @param messageId      消息 ID
     * @param context        短期签名上下文
     * @return Agent 处理结果视图
     */
    default AgentResponseVO processAction(String conversationId, AgentType agentType,
                                          String actionId, String decision, String remark,
                                          String messageId, AgentContext context) {
        String content = ("confirm".equalsIgnoreCase(decision) ? "确认" : "取消")
                + (remark != null && !remark.isBlank() ? " " + remark.trim() : "");
        return process(conversationId, agentType, content, messageId, context);
    }

    /**
     * 删除指定会话及关联的 Checkpoint 和消息历史。
     *
     * @param conversationId 会话 ID
     * @param context        已签发的短期用户上下文
     */
    void deleteConversation(String conversationId, AgentContext context);
}
