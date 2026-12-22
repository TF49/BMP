<template>
  <div class="agent-chart-card">
    <div class="agent-chart-header">
      <div class="agent-chart-title">
        <span class="agent-chart-icon-wrap">
          <el-icon><DataAnalysis /></el-icon>
        </span>
        <span class="agent-chart-name">{{ displayTitle }}</span>
      </div>
      <div class="agent-chart-tags">
        <el-tag size="small" effect="plain" type="primary" round>动态受控图表</el-tag>
      </div>
    </div>

    <div v-if="isEmpty" class="agent-chart__empty">
      <el-empty :description="emptyText" :image-size="70" />
    </div>
    <div v-else ref="chartRef" class="agent-chart__canvas"></div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { DataAnalysis } from '@element-plus/icons-vue'
import * as echarts from '@/utils/echarts'

const props = defineProps({
  // 受控图表结构：{ chartType, title, categories[], yCategories[], series[], empty, emptyText }
  chartData: {
    type: Object,
    required: true
  }
})

const chartRef = ref(null)
let chartInstance = null
let resizeObserver = null

const isEmpty = computed(() => {
  const d = props.chartData || {}
  return d.empty === true || !Array.isArray(d.series) || d.series.length === 0
})

const displayTitle = computed(() => {
  return props.chartData?.title || '经营数据可视化'
})

const emptyText = computed(() => props.chartData?.emptyText || '当前暂无相关经营数据')

// 现代商业图表调色盘
const PALETTE = ['#2563EB', '#059669', '#D97706', '#7C3AED', '#DB2777', '#0891B2']

/** 将受控结构映射为 ECharts option。前端不生成任意脚本，仅消费后端数据。 */
function buildOption(data) {
  const type = (data.chartType || 'bar').toLowerCase()
  const categories = Array.isArray(data.categories) ? data.categories : []
  const series = Array.isArray(data.series) ? data.series : []

  // 基础 tooltip 样式
  const baseTooltip = {
    backgroundColor: 'rgba(15, 23, 42, 0.88)',
    borderColor: 'rgba(255, 255, 255, 0.1)',
    borderWidth: 1,
    padding: [8, 12],
    textStyle: { color: '#F8FAFC', fontSize: 13 },
    extraCssText: 'border-radius: 8px; box-shadow: 0 4px 14px rgba(0,0,0,0.2); backdrop-filter: blur(4px);'
  }

  if (type === 'pie') {
    const first = series[0] || { data: [] }
    const pieData = categories.length
      ? categories.map((name, i) => ({ name, value: first.data?.[i] ?? 0 }))
      : (first.data || []).map((v, i) => ({ name: `项${i + 1}`, value: v }))
    return {
      color: PALETTE,
      tooltip: {
        ...baseTooltip,
        trigger: 'item',
        formatter: '{b}: <strong>{c}</strong> ({d}%)'
      },
      legend: {
        bottom: 8,
        type: 'scroll',
        itemWidth: 12,
        itemHeight: 12,
        textStyle: { color: '#64748B', fontSize: 12 }
      },
      series: [
        {
          name: first.name || data.title || '构成',
          type: 'pie',
          radius: ['45%', '72%'],
          center: ['50%', '46%'],
          data: pieData,
          itemStyle: {
            borderRadius: 6,
            borderColor: '#FFFFFF',
            borderWidth: 2
          },
          label: {
            formatter: '{b}\n{d}%',
            color: '#475569',
            fontSize: 12
          }
        }
      ]
    }
  }

  if (type === 'heatmap') {
    const yCategories = Array.isArray(data.yCategories) ? data.yCategories : []
    const first = series[0] || { data: [] }
    const points = Array.isArray(first.data) ? first.data : []
    const values = points
      .map((p) => (Array.isArray(p) ? Number(p[2]) : Number(p)))
      .filter((v) => !Number.isNaN(v))
    const maxVal = values.length ? Math.max(...values) : 1
    return {
      tooltip: {
        ...baseTooltip,
        position: 'top',
        formatter: (params) => {
          const val = Array.isArray(params.data) ? params.data[2] : params.data
          return `${params.name || ''} 利用率: <strong>${val}%</strong>`
        }
      },
      grid: { top: 20, bottom: 56, left: 70, right: 24 },
      xAxis: {
        type: 'category',
        data: categories,
        splitArea: { show: true },
        axisLabel: { color: '#64748B', fontSize: 12 },
        axisLine: { lineStyle: { color: '#CBD5E1' } }
      },
      yAxis: {
        type: 'category',
        data: yCategories,
        splitArea: { show: true },
        axisLabel: { color: '#64748B', fontSize: 12 },
        axisLine: { lineStyle: { color: '#CBD5E1' } }
      },
      visualMap: {
        min: 0,
        max: maxVal,
        calculable: true,
        orient: 'horizontal',
        left: 'center',
        bottom: 4,
        inRange: {
          color: ['#EFF6FF', '#93C5FD', '#3B82F6', '#1D4ED8', '#1E3A8A']
        },
        textStyle: { color: '#64748B', fontSize: 11 }
      },
      series: [
        {
          name: first.name || '利用率',
          type: 'heatmap',
          data: points,
          itemStyle: {
            borderRadius: 3
          },
          emphasis: {
            itemStyle: {
              shadowBlur: 10,
              shadowColor: 'rgba(37, 99, 235, 0.4)'
            }
          }
        }
      ]
    }
  }

  // line / bar（未知类型退化为 bar）
  const echartType = type === 'line' ? 'line' : 'bar'
  return {
    color: PALETTE,
    tooltip: {
      ...baseTooltip,
      trigger: 'axis'
    },
    legend: series.length > 1 ? {
      bottom: 4,
      type: 'scroll',
      itemWidth: 12,
      itemHeight: 12,
      textStyle: { color: '#64748B', fontSize: 12 }
    } : undefined,
    grid: {
      top: 24,
      bottom: series.length > 1 ? 48 : 28,
      left: 56,
      right: 24
    },
    xAxis: {
      type: 'category',
      data: categories,
      boundaryGap: echartType === 'bar',
      axisLabel: { color: '#64748B', fontSize: 12 },
      axisLine: { lineStyle: { color: '#E2E8F0' } },
      axisTick: { show: false }
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: '#64748B', fontSize: 12 },
      splitLine: { lineStyle: { color: '#F1F5F9', type: 'dashed' } }
    },
    series: series.map((s, idx) => {
      const color = PALETTE[idx % PALETTE.length]
      if (echartType === 'line') {
        return {
          name: s.name,
          type: 'line',
          smooth: 0.35,
          showSymbol: true,
          symbolSize: 6,
          itemStyle: { color },
          lineStyle: { width: 3 },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: `${color}33` },
              { offset: 1, color: `${color}02` }
            ])
          },
          data: Array.isArray(s.data) ? s.data : []
        }
      }
      return {
        name: s.name,
        type: 'bar',
        barMaxWidth: 32,
        itemStyle: {
          borderRadius: [5, 5, 0, 0],
          color
        },
        data: Array.isArray(s.data) ? s.data : []
      }
    })
  }
}

function renderChart() {
  if (isEmpty.value || !chartRef.value) return
  if (!chartInstance) {
    chartInstance = echarts.init(chartRef.value)
  }
  chartInstance.setOption(buildOption(props.chartData), true)
  chartInstance.resize()
}

onMounted(async () => {
  await nextTick()
  renderChart()
  if (chartRef.value && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      chartInstance && chartInstance.resize()
    })
    resizeObserver.observe(chartRef.value)
  }
})

watch(
  () => props.chartData,
  async () => {
    await nextTick()
    renderChart()
  },
  { deep: true }
)

onBeforeUnmount(() => {
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
  if (chartInstance) {
    chartInstance.dispose()
    chartInstance = null
  }
})
</script>

<style scoped>
.agent-chart-card {
  width: 100%;
  margin: 14px 0 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 14px 16px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.02);
}

.agent-chart-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid #f1f5f9;
}

.agent-chart-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.agent-chart-icon-wrap {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  background: #eff6ff;
  color: #2563eb;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
}

.agent-chart-name {
  font-size: 13.5px;
  font-weight: 600;
  color: #1e293b;
}

.agent-chart__canvas {
  width: 100%;
  height: 310px;
}

.agent-chart__empty {
  display: flex;
  justify-content: center;
  padding: 16px 0;
}
</style>
