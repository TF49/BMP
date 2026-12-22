package com.badminton.bmp.config;

import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.method.configuration.EnableMethodSecurity;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;

/**
 * Spring Security配置类
 * 用于配置权限控制规则
 */
@Configuration
@EnableWebSecurity
@EnableMethodSecurity(prePostEnabled = true)
public class SecurityConfig {

    @Autowired
    private JwtAuthenticationFilter jwtAuthenticationFilter;

    @Autowired
    private com.badminton.bmp.modules.agent.security.AgentToolAuthenticationFilter agentToolAuthenticationFilter;

    @Bean
    public SecurityFilterChain securityFilterChain(HttpSecurity http) throws Exception {
        http
            // 启用CORS配置
            .cors(cors -> cors.disable())
            // SockJS 可能会用 iframe transport；DENY 会导致浏览器控制台报错并影响降级策略
            .headers(headers -> headers.frameOptions(frame -> frame.sameOrigin()))
            // 关闭CSRF保护
            .csrf(csrf -> csrf.disable())
            // 不使用Session
            .sessionManagement(session -> session.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
            // 添加JWT认证过滤器
            .addFilterBefore(jwtAuthenticationFilter, UsernamePasswordAuthenticationFilter.class)
            // Agent Tool 认证过滤器：先于 JWT 过滤器处理 /api/agent-tools/**，
            // 用服务凭证 + 短期签名上下文替代前端 JWT。
            .addFilterBefore(agentToolAuthenticationFilter, JwtAuthenticationFilter.class)
            // 配置权限控制规则
            .authorizeHttpRequests(authz -> authz
                // WebSocket 握手放行（含 Web SockJS `/ws` 与小程序原生 `/ws-native`），
                // 鉴权在 STOMP CONNECT 阶段由 WebSocketAuthInterceptor 完成
                .requestMatchers("/ws", "/ws/**", "/ws-native", "/ws-native/**").permitAll()
                // Agent Tool 接口不走前端 JWT，鉴权由 AgentToolAuthenticationFilter 完成
                .requestMatchers("/api/agent-tools/**").permitAll()
                // 允许匿名：登录、注册、刷新Token
                .requestMatchers("/api/auth/login", "/api/auth/register", "/api/auth/refresh", "/api/auth/check-lock/**", "/api/auth/forgot-password").permitAll()
                // 反馈可匿名提交（可选带 token 关联用户）
                .requestMatchers(HttpMethod.POST, "/api/feedback").permitAll()
                // 允许匿名访问上传的静态资源（图片等）
                .requestMatchers(HttpMethod.GET, "/api/uploads/**").permitAll()
                // Swagger/OpenAPI 文档与调试（无需登录）
                .requestMatchers("/swagger-ui.html", "/swagger-ui/**", "/v3/api-docs/**").permitAll()
                // 支付超时只读配置（倒计时对齐服务端时间，无需登录）
                .requestMatchers(HttpMethod.GET, "/api/payment/auto-cancel/config").permitAll()
                // 官网首页「运营概览」展示性汇总（无敏感信息，无需登录）
                .requestMatchers(HttpMethod.GET, "/api/site/overview").permitAll()
                // 其余 /api/auth 及其他接口需要认证
                .anyRequest().authenticated()
            )
            // 异常处理：区分未登录/凭证失效 (401) 与角色权限不足 (403)
            .exceptionHandling(exceptions -> exceptions
                .authenticationEntryPoint((request, response, authException) -> {
                    response.setContentType("application/json;charset=UTF-8");
                    response.setStatus(HttpServletResponse.SC_UNAUTHORIZED);
                    response.getWriter().write("{\"code\":401,\"message\":\"未登录或登录已过期，请重新登录\",\"data\":null}");
                })
                .accessDeniedHandler((request, response, accessDeniedException) -> {
                    response.setContentType("application/json;charset=UTF-8");
                    response.setStatus(HttpServletResponse.SC_FORBIDDEN);
                    response.getWriter().write("{\"code\":403,\"message\":\"权限不足，无法访问该资源\",\"data\":null}");
                })
            );
        
        return http.build();
    }
}
