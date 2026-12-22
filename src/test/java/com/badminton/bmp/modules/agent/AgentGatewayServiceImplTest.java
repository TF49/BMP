package com.badminton.bmp.modules.agent;

import com.badminton.bmp.common.exception.BusinessException;
import com.badminton.bmp.common.util.SecurityUtils;
import com.badminton.bmp.modules.agent.client.AgentServiceClient;
import com.badminton.bmp.modules.agent.dto.AgentActionRequest;
import com.badminton.bmp.modules.agent.enums.AgentType;
import com.badminton.bmp.modules.agent.security.AgentContext;
import com.badminton.bmp.modules.agent.security.AgentContextSigner;
import com.badminton.bmp.modules.agent.service.impl.AgentGatewayServiceImpl;
import com.badminton.bmp.modules.agent.support.AgentActionIdempotencyService;
import com.badminton.bmp.modules.agent.support.AgentConversationRateLimiter;
import com.badminton.bmp.modules.agent.vo.AgentResponseVO;
import com.badminton.bmp.modules.system.entity.User;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.MockedStatic;
import org.mockito.Mockito;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class AgentGatewayServiceImplTest {

    private static final String CONV_ID = "conv_booking_abc123";

    private AgentServiceClient client;
    private AgentContextSigner signer;
    private AgentConversationRateLimiter rateLimiter;
    private AgentActionIdempotencyService idempotencyService;
    private AgentGatewayServiceImpl service;
    private MockedStatic<SecurityUtils> securityUtils;

    @BeforeEach
    void setUp() {
        client = Mockito.mock(AgentServiceClient.class);
        signer = Mockito.mock(AgentContextSigner.class);
        rateLimiter = new AgentConversationRateLimiter();
        idempotencyService = new AgentActionIdempotencyService(null);
        service = new AgentGatewayServiceImpl(client, signer, rateLimiter, idempotencyService);

        User user = new User();
        user.setId(1001L);
        user.setRole("MEMBER");
        user.setVenueId(1L);

        securityUtils = Mockito.mockStatic(SecurityUtils.class);
        securityUtils.when(SecurityUtils::getCurrentUser).thenReturn(user);
        when(signer.issue(eq("1001"), eq("MEMBER"), eq(1L), any()))
                .thenReturn(new AgentContext("1001", "MEMBER", 1L, 1000L, 9999999999999L, "nonce-1", "trace-1"));
    }

    @AfterEach
    void tearDown() {
        securityUtils.close();
    }

    @Test
    void confirmActionIsIdempotentAndReplaysFirstResult() {
        AgentResponseVO vo = new AgentResponseVO();
        vo.setConversationId(CONV_ID);
        vo.setResponse("已创建待支付预约 BK001");
        vo.setType("text");
        when(client.processAction(eq(CONV_ID), eq(AgentType.BOOKING), eq("act_1"), eq("confirm"), eq("备注"), any(), any()))
                .thenReturn(vo);

        AgentActionRequest req = new AgentActionRequest();
        req.setRemark("备注");

        AgentResponseVO first = service.confirmAction(CONV_ID, "act_1", req);
        AgentResponseVO second = service.confirmAction(CONV_ID, "act_1", req);

        assertEquals("已创建待支付预约 BK001", first.getResponse());
        assertEquals("已创建待支付预约 BK001", second.getResponse());
        verify(client, times(1)).processAction(eq(CONV_ID), eq(AgentType.BOOKING), eq("act_1"), eq("confirm"), eq("备注"), any(), any());
    }

    @Test
    void rejectAfterConfirmThrowsConflict() {
        AgentResponseVO vo = new AgentResponseVO();
        vo.setConversationId(CONV_ID);
        vo.setResponse("已创建待支付预约 BK002");
        when(client.processAction(eq(CONV_ID), eq(AgentType.BOOKING), eq("act_2"), eq("confirm"), any(), any(), any()))
                .thenReturn(vo);

        service.confirmAction(CONV_ID, "act_2", null);

        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.rejectAction(CONV_ID, "act_2", null));
        assertEquals(409, ex.getCode());
    }

    @Test
    void confirmAfterRejectThrowsConflict() {
        AgentResponseVO vo = new AgentResponseVO();
        vo.setConversationId(CONV_ID);
        vo.setResponse("已取消本次预约");
        when(client.processAction(eq(CONV_ID), eq(AgentType.BOOKING), eq("act_3"), eq("reject"), any(), any(), any()))
                .thenReturn(vo);

        service.rejectAction(CONV_ID, "act_3", null);

        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.confirmAction(CONV_ID, "act_3", null));
        assertEquals(409, ex.getCode());
    }

    @Test
    void failedConfirmReleasesPendingLockForRetry() {
        AgentResponseVO vo = new AgentResponseVO();
        vo.setConversationId(CONV_ID);
        vo.setResponse("重试成功 BK004");
        when(client.processAction(eq(CONV_ID), eq(AgentType.BOOKING), eq("act_4"), eq("confirm"), any(), any(), any()))
                .thenThrow(new BusinessException(503, "下游临时失败"))
                .thenReturn(vo);

        assertThrows(BusinessException.class, () -> service.confirmAction(CONV_ID, "act_4", null));

        AgentResponseVO retry = service.confirmAction(CONV_ID, "act_4", null);
        assertEquals("重试成功 BK004", retry.getResponse());
        verify(client, times(2)).processAction(eq(CONV_ID), eq(AgentType.BOOKING), eq("act_4"), eq("confirm"), any(), any(), any());
    }
}
