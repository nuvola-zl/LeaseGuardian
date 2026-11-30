package com.smartlease.service.impl;

import com.smartlease.dto.CheckoutCancelRequest;
import com.smartlease.dto.CheckoutCaseCreateRequest;
import com.smartlease.dto.CheckoutConfirmRequest;
import com.smartlease.dto.SettlementGenerateRequest;
import com.smartlease.entity.Bill;
import com.smartlease.entity.BillItem;
import com.smartlease.entity.CheckoutCase;
import com.smartlease.entity.DamageItem;
import com.smartlease.entity.Lease;
import com.smartlease.common.exception.BusinessException;
import com.smartlease.mapper.BillItemMapper;
import com.smartlease.mapper.BillMapper;
import com.smartlease.mapper.CheckoutCaseMapper;
import com.smartlease.mapper.DamageItemMapper;
import com.smartlease.mapper.LeaseMapper;
import com.baomidou.mybatisplus.core.MybatisConfiguration;
import com.baomidou.mybatisplus.core.metadata.TableInfoHelper;
import org.apache.ibatis.builder.MapperBuilderAssistant;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.atLeastOnce;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * CheckoutServiceImpl 单元测试：结算公式 / 状态机 / 并发与边界。
 * 跑法：mvn test -Dtest=CheckoutServiceImplTest
 */
@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class CheckoutServiceImplTest {

    private static final Long TENANT = 1L;
    private static final Long LEASE_ID = 10L;
    private static final Long CASE_ID = 100L;
    private static final Long BILL_ID = 1000L;

    @Mock CheckoutCaseMapper checkoutCaseMapper;
    @Mock DamageItemMapper damageItemMapper;
    @Mock BillMapper billMapper;
    @Mock BillItemMapper billItemMapper;
    @Mock LeaseMapper leaseMapper;

    @InjectMocks CheckoutServiceImpl service;

    private Lease activeLease;
    private CheckoutCase applyingCase;

    /**
     * MyBatis-Plus 的 lambda 操作依赖"字段映射缓存"，真实环境由 Spring 启动时建立；
     * 裸 mock 测试里没有 Spring，需手动为涉及的实体建缓存（业界标准做法）。
     */
    @BeforeAll
    static void initMybatisPlusCache() {
        MapperBuilderAssistant assistant = new MapperBuilderAssistant(new MybatisConfiguration(), "");
        TableInfoHelper.initTableInfo(assistant, CheckoutCase.class);
        TableInfoHelper.initTableInfo(assistant, Lease.class);
        TableInfoHelper.initTableInfo(assistant, Bill.class);
        TableInfoHelper.initTableInfo(assistant, BillItem.class);
        TableInfoHelper.initTableInfo(assistant, DamageItem.class);
    }

    @BeforeEach
    void setUp() {
        activeLease = new Lease();
        activeLease.setId(LEASE_ID);
        activeLease.setTenantId(TENANT);
        activeLease.setStartDate(LocalDate.of(2026, 6, 10));
        activeLease.setEndDate(LocalDate.of(2027, 4, 29));
        activeLease.setMonthlyRent(new BigDecimal("800.00"));
        activeLease.setDeposit(new BigDecimal("1600.00"));
        activeLease.setStatus("ACTIVE");

        applyingCase = new CheckoutCase();
        applyingCase.setId(CASE_ID);
        applyingCase.setTenantId(TENANT);
        applyingCase.setLeaseId(LEASE_ID);
        applyingCase.setRequestId("case-req-1");
        applyingCase.setStatus("APPLYING");
        applyingCase.setMoveOutDate(LocalDate.of(2026, 12, 15));
        applyingCase.setSettlementVersion(0);
        applyingCase.setHasPendingDamage(false);
        applyingCase.setVersion(0);

        // 通用底座：更新默认成功、按主键查询返回预置对象
        when(checkoutCaseMapper.update(any(), any())).thenReturn(1);
        when(leaseMapper.update(any(), any())).thenReturn(1);
        when(billMapper.update(any(), any())).thenReturn(1);
        when(checkoutCaseMapper.selectById(anyLong())).thenAnswer(inv -> {
            long id = inv.getArgument(0);
            if (id == CASE_ID) return applyingCase;
            return null;
        });
        when(leaseMapper.selectById(LEASE_ID)).thenReturn(activeLease);
    }

    // ---------- 造数小工具 ----------

    private CheckoutCaseCreateRequest createReq(String requestId, LocalDate moveOut) {
        return new CheckoutCaseCreateRequest(requestId, moveOut);
    }

    private DamageItem tenantDamage(BigDecimal finalAmount, String reviewStatus) {
        DamageItem d = new DamageItem();
        d.setId(500L);
        d.setCaseId(CASE_ID);
        d.setTenantId(TENANT);
        d.setItemName("浴缸");
        d.setResponsibility("TENANT");
        d.setReviewStatus(reviewStatus);
        d.setReferenceAmount(finalAmount);
        d.setFinalAmount(finalAmount);
        d.setBasisDocId("checkout_policy");
        d.setBasisClauseNo("CLAUSE-DAMAGE");
        d.setBasisExcerpt("人为损坏应赔偿");
        return d;
    }

    private Bill openUtilityBill(BigDecimal amount) {
        Bill b = new Bill();
        b.setId(2000L);
        b.setTenantId(TENANT);
        b.setLeaseId(LEASE_ID);
        b.setBillType("UTILITY_DEBT");
        b.setAmount(amount);
        b.setStatus("OPEN");
        return b;
    }

    // ---------- 创建退租单 ----------

    @Test
    void createCase_noLease_throwsNotFound() {
        when(leaseMapper.selectOne(any())).thenReturn(null);
        BusinessException e = assertThrows(BusinessException.class,
                () -> service.createCase(TENANT, createReq("req-x", null)));
        assertTrue(e.getMessage().contains("lease"), "应对无租约报租约类错误，实际: " + e.getMessage());
    }

    @Test
    void createCase_leaseTerminating_throwsConflict() {
        activeLease.setStatus("TERMINATING");
        when(leaseMapper.selectOne(any())).thenReturn(activeLease);
        BusinessException e = assertThrows(BusinessException.class,
                () -> service.createCase(TENANT, createReq("req-x", null)));
        assertTrue(e.getMessage().contains("terminating"), "实际: " + e.getMessage());
    }

    @Test
    void createCase_duplicateRequestId_returnsExisting() {
        CheckoutCase existed = new CheckoutCase();
        existed.setId(999L);
        existed.setTenantId(TENANT);
        existed.setRequestId("req-dup");
        when(checkoutCaseMapper.selectOne(any())).thenReturn(existed);

        CheckoutCase result = service.createCase(TENANT, createReq("req-dup", null));
        assertEquals(999L, result.getId());
        verify(checkoutCaseMapper, never()).insert(any(CheckoutCase.class));
    }

    @Test
    void createCase_success_startsApplying() {
        when(leaseMapper.selectOne(any())).thenReturn(activeLease);
        when(checkoutCaseMapper.selectOne(any())).thenReturn(null);
        when(checkoutCaseMapper.insert(any(CheckoutCase.class))).thenAnswer(inv -> {
            CheckoutCase c = inv.getArgument(0);
            c.setId(CASE_ID);
            return 1;
        });

        CheckoutCase result = service.createCase(TENANT, createReq("req-new", LocalDate.of(2026, 12, 15)));
        assertEquals(CASE_ID, result.getId());
        assertEquals("APPLYING", result.getStatus());
        verify(leaseMapper, atLeastOnce()).update(any(), any());   // 租约 ACTIVE -> TERMINATING
    }

    // ---------- 结算公式 ----------

    @Test
    void generateSettlement_missingMoveOutDate_throwsBadRequest() {
        applyingCase.setMoveOutDate(null);
        BusinessException e = assertThrows(BusinessException.class,
                () -> service.generateSettlement(TENANT, CASE_ID, new SettlementGenerateRequest("req-s1")));
        assertTrue(e.getMessage().contains("moveOutDate"), "实际: " + e.getMessage());
    }

    @Test
    void generateSettlement_computesRefundAndWritesBillItems() {
        // 待人工不算钱；已核定 TENANT 500；水电欠费 100
        DamageItem pending = tenantDamage(new BigDecimal("200"), "PENDING");
        pending.setResponsibility("MANUAL_PENDING");
        pending.setFinalAmount(null);
        DamageItem resolved = tenantDamage(new BigDecimal("500"), "RESOLVED");
        when(damageItemMapper.selectList(any())).thenReturn(List.of(pending, resolved));
        when(billMapper.selectList(any())).thenReturn(List.of(openUtilityBill(new BigDecimal("100.00"))));
        when(billMapper.insert(any(Bill.class))).thenAnswer(inv -> {
            Bill b = inv.getArgument(0);
            b.setId(BILL_ID);
            return 1;
        });
        Bill finalBill = new Bill();
        finalBill.setId(BILL_ID);
        when(billMapper.selectById(BILL_ID)).thenReturn(finalBill);

        service.generateSettlement(TENANT, CASE_ID, new SettlementGenerateRequest("req-s2"));

        // 应退 = 押金1600 + 剩余整月3*800=2400 - 水电100 - 损坏500 = 3400
        ArgumentCaptor<Bill> billCaptor = ArgumentCaptor.forClass(Bill.class);
        verify(billMapper).insert(billCaptor.capture());
        assertEquals(0, new BigDecimal("3400.00").compareTo(billCaptor.getValue().getAmount()));
        assertEquals("SETTLEMENT_REFUND", billCaptor.getValue().getBillType());
        assertEquals("REFUND", billCaptor.getValue().getDirection());

        // 明细四行：押金 / 剩余租金 / 水电 / 损坏（待人工项不产生行）
        ArgumentCaptor<BillItem> itemCaptor = ArgumentCaptor.forClass(BillItem.class);
        verify(billItemMapper, times(4)).insert(itemCaptor.capture());
        Set<String> codes = itemCaptor.getAllValues().stream()
                .map(BillItem::getItemCode).collect(Collectors.toSet());
        assertTrue(codes.contains("DEPOSIT_REFUND"));
        assertTrue(codes.contains("UNUSED_RENT"));
        assertTrue(codes.contains("UTILITY_DEBT"));
        assertTrue(codes.contains("DAMAGE_COMPENSATION"));
    }

    // ---------- 确认闸口 ----------

    @Test
    void confirm_versionMismatch_throwsConflict() {
        applyingCase.setStatus("AWAITING_CONFIRM");
        applyingCase.setSettlementVersion(3);
        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(TENANT, CASE_ID, new CheckoutConfirmRequest("req-c2", 2)));
        assertTrue(e.getMessage().contains("version"), "实际: " + e.getMessage());
    }

    @Test
    void confirm_pendingDamage_throwsConflict() {
        applyingCase.setStatus("AWAITING_CONFIRM");
        applyingCase.setSettlementVersion(3);
        applyingCase.setHasPendingDamage(true);
        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(TENANT, CASE_ID, new CheckoutConfirmRequest("req-c3", 3)));
        assertTrue(e.getMessage().contains("pending"), "实际: " + e.getMessage());
    }

    @Test
    void confirm_alreadyEndedCase_throwsConflict() {
        applyingCase.setStatus("COMPLETED");
        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(TENANT, CASE_ID, new CheckoutConfirmRequest("req-c4", 0)));
        assertTrue(e.getMessage().contains("ended"), "实际: " + e.getMessage());
    }

    @Test
    void confirm_success_closesEverything() {
        applyingCase.setStatus("AWAITING_CONFIRM");
        applyingCase.setSettlementVersion(3);
        applyingCase.setSettlementBillId(BILL_ID);
        activeLease.setStatus("TERMINATING");

        Bill settlement = new Bill();
        settlement.setId(BILL_ID);
        settlement.setStatus("OPEN");
        when(billMapper.selectById(BILL_ID)).thenReturn(settlement);

        service.confirm(TENANT, CASE_ID, new CheckoutConfirmRequest("req-c3", 3));

        verify(checkoutCaseMapper, atLeastOnce()).update(any(), any());  // 单 -> COMPLETED
        verify(leaseMapper, atLeastOnce()).update(any(), any());         // 租约 -> TERMINATED
        verify(billMapper, atLeastOnce()).update(any(), any());            // 账单关闭（含水电批量关闭）
    }

    // ---------- 取消 ----------

    @Test
    void cancel_success_restoresLease() {
        activeLease.setStatus("TERMINATING");
        applyingCase.setSettlementBillId(BILL_ID);
        Bill settlement = new Bill();
        settlement.setId(BILL_ID);
        settlement.setStatus("OPEN");
        when(billMapper.selectById(BILL_ID)).thenReturn(settlement);

        service.cancel(TENANT, CASE_ID, new CheckoutCancelRequest("req-c1"));

        verify(checkoutCaseMapper, atLeastOnce()).update(any(), any());  // 单 -> CANCELLED
        verify(leaseMapper, atLeastOnce()).update(any(), any());         // 租约回 ACTIVE
        verify(billMapper, atLeastOnce()).update(any(), any());          // 结算单作废
    }
}