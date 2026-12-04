import { BarChart, LineChart } from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from "echarts/components";
import { graphic, init, use } from "echarts/core";
import type { EChartsOption } from "echarts";
import { CanvasRenderer } from "echarts/renderers";

import type { DailyResponse, MonthlyResponse, YearlyResponse } from "./types";
import {
  MONTH_NAMES,
  formatKwh,
  formatMonthShort,
  formatPower,
  formatPowerAxis,
} from "./format";

use([
  LineChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  CanvasRenderer,
]);

type ChartInstance = ReturnType<typeof init>;

interface Palette {
  accent: string;
  accent2: string;
  accentDim: string;
  muted: string;
  border: string;
  surface: string;
  text: string;
}

let palette: Palette | null = null;

function colors(): Palette {
  if (!palette) {
    const style = getComputedStyle(document.documentElement);
    const read = (name: string, fallback: string) =>
      style.getPropertyValue(name).trim() || fallback;
    palette = {
      accent: read("--accent", "#f5a524"),
      accent2: read("--accent-2", "#38bdf8"),
      accentDim: "#b77912",
      muted: read("--muted", "#93a4bd"),
      border: read("--border", "#1f2d45"),
      surface: read("--surface", "#111c2e"),
      text: read("--text", "#e6edf7"),
    };
  }
  return palette;
}

const FONT = '"Inter Variable", Inter, system-ui, sans-serif';

function axisLabel(color: string) {
  return { color, fontSize: 11, fontFamily: FONT, hideOverlap: true };
}

function splitLine(color: string) {
  return { lineStyle: { color, type: "solid" as const } };
}

function tooltipBase(color: Palette) {
  return {
    trigger: "axis" as const,
    backgroundColor: color.surface,
    borderColor: color.border,
    borderWidth: 1,
    padding: [8, 10] as [number, number],
    textStyle: { color: color.text, fontSize: 12, fontFamily: FONT },
    extraCssText: "border-radius:8px;box-shadow:none;",
    axisPointer: {
      type: "line" as const,
      lineStyle: { color: color.border },
    },
  };
}

function tooltipIndex(params: unknown): number {
  const list = params as Array<{ dataIndex?: number }>;
  return list[0]?.dataIndex ?? 0;
}

function row(label: string, value: string, color: string): string {
  return `<div style="display:flex;justify-content:space-between;gap:18px;line-height:1.7"><span style="color:${color}">${label}</span><span style="font-weight:600">${value}</span></div>`;
}

class BaseChart {
  protected readonly chart: ChartInstance;
  private readonly observer: ResizeObserver;

  constructor(
    container: HTMLElement,
    private readonly overlay: HTMLElement,
  ) {
    this.chart = init(container, undefined, { renderer: "canvas" });
    this.observer = new ResizeObserver(() => this.chart.resize());
    this.observer.observe(container);
  }

  /** Returns true when the chart was cleared for lack of data. */
  protected setEmpty(empty: boolean): boolean {
    this.overlay.hidden = !empty;
    if (empty) this.chart.clear();
    return empty;
  }

  protected apply(option: EChartsOption): void {
    this.chart.setOption(option, { notMerge: false, lazyUpdate: true });
  }
}

export class DailyChart extends BaseChart {
  render(data: DailyResponse): void {
    const empty = data.points.length === 0;
    if (this.setEmpty(empty)) return;
    const c = colors();
    const times = data.points.map((point) => point.time);
    const power = data.points.map((point) => point.power_w);
    const energy = data.points.map((point) => point.energy_kwh);
    const design = data.points.map(() => data.reference_kwh);

    const option: EChartsOption = {
      animationDuration: 250,
      textStyle: { fontFamily: FONT, color: c.text },
      grid: { left: 48, right: 48, top: 76, bottom: 28 },
      legend: {
        top: 0,
        left: 0,
        right: 0,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
        data: ["Power to grid", "Cumulative energy", "Design reference"],
      },
      tooltip: {
        ...tooltipBase(c),
        formatter: (params: unknown) => {
          const point = data.points[tooltipIndex(params)];
          if (!point) return "";
          return [
            `<div style="color:${c.muted};font-size:11px;margin-bottom:3px">${point.time}</div>`,
            row("Power to grid", formatPower(point.power_w), c.muted),
            row("PV power", formatPower(point.pv_power_w), c.muted),
            row("Cumulative energy", formatKwh(point.energy_kwh, 3), c.muted),
            row("Design", formatKwh(data.reference_kwh, 3), c.muted),
          ].join("");
        },
      },
      xAxis: {
        type: "category",
        data: times,
        boundaryGap: false,
        axisLine: { lineStyle: { color: c.border } },
        axisTick: { show: false },
        axisLabel: axisLabel(c.muted),
      },
      yAxis: [
        {
          type: "value",
          name: "Power (W)",
          nameTextStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
          min: 0,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            ...axisLabel(c.muted),
            formatter: (value: number) => formatPowerAxis(value),
          },
          splitLine: splitLine(c.border),
        },
        {
          type: "value",
          name: "Energy (kWh)",
          nameTextStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
          min: 0,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: axisLabel(c.muted),
          splitLine: { show: false },
        },
      ],
      series: [
        {
          id: "power",
          name: "Power to grid",
          type: "line",
          data: power,
          showSymbol: false,
          smooth: false,
          lineStyle: { width: 2, color: c.accent },
          itemStyle: { color: c.accent },
          areaStyle: {
            color: new graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: "rgba(245, 165, 36, 0.28)" },
              { offset: 1, color: "rgba(245, 165, 36, 0.02)" },
            ]),
          },
          emphasis: { focus: "series" },
        },
        {
          id: "energy",
          name: "Cumulative energy",
          type: "line",
          data: energy,
          yAxisIndex: 1,
          showSymbol: false,
          step: "end",
          lineStyle: { width: 2, color: c.accent2 },
          itemStyle: { color: c.accent2 },
          emphasis: { focus: "series" },
        },
        {
          id: "design",
          name: "Design reference",
          type: "line",
          data: design,
          yAxisIndex: 1,
          showSymbol: false,
          symbol: "none",
          lineStyle: { width: 1, type: "dashed", color: c.muted },
          itemStyle: { color: c.muted },
          tooltip: { show: true },
        },
      ],
    };
    this.apply(option);
  }
}

export class MonthlyChart extends BaseChart {
  render(data: MonthlyResponse, selectedDate: string | null): void {
    const hasData = data.days.some((day) => day.production_kwh !== null);
    if (this.setEmpty(!hasData)) return;
    const c = colors();
    const highlight = data.days.findIndex((day) => day.date === selectedDate);
    const labels = data.days.map((_day, index) => String(index + 1));
    const production = data.days.map((day, index) => ({
      value: day.production_kwh,
      itemStyle: {
        color: index === highlight ? c.accent : c.accentDim,
        borderRadius: [3, 3, 0, 0] as [number, number, number, number],
      },
    }));

    const option: EChartsOption = {
      animationDuration: 250,
      textStyle: { fontFamily: FONT, color: c.text },
      grid: { left: 48, right: 24, top: 56, bottom: 28 },
      legend: {
        top: 0,
        left: 0,
        right: 0,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
        data: ["Production", "Design reference"],
      },
      tooltip: {
        ...tooltipBase(c),
        formatter: (params: unknown) => {
          const day = data.days[tooltipIndex(params)];
          if (!day) return "";
          return [
            `<div style="color:${c.muted};font-size:11px;margin-bottom:3px">${day.date}</div>`,
            row("Production", formatKwh(day.production_kwh, 2), c.muted),
            row("Design", formatKwh(day.reference_kwh, 3), c.muted),
            row("Peak", formatPower(day.peak_power_w), c.muted),
          ].join("");
        },
      },
      xAxis: {
        type: "category",
        data: labels,
        axisLine: { lineStyle: { color: c.border } },
        axisTick: { show: false },
        axisLabel: axisLabel(c.muted),
      },
      yAxis: {
        type: "value",
        name: "kWh",
        nameTextStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
        min: 0,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: axisLabel(c.muted),
        splitLine: splitLine(c.border),
      },
      series: [
        {
          id: "production",
          name: "Production",
          type: "bar",
          data: production,
          barMaxWidth: 18,
          emphasis: { focus: "series" },
        },
        {
          id: "design",
          name: "Design reference",
          type: "line",
          data: data.days.map(() => data.reference_daily_kwh),
          symbol: "none",
          lineStyle: { width: 1, type: "dashed", color: c.muted },
          itemStyle: { color: c.muted },
          z: 3,
        },
      ],
    };
    this.apply(option);
  }
}

export class YearlyChart extends BaseChart {
  render(data: YearlyResponse, selectedDate: string | null): void {
    const hasData = data.months.some((month) => month.production_kwh !== null);
    if (this.setEmpty(!hasData)) return;
    const c = colors();
    const selectedYear = selectedDate ? Number(selectedDate.slice(0, 4)) : null;
    const selectedMonth = selectedDate ? Number(selectedDate.slice(5, 7)) : null;
    const highlight = selectedYear === data.year ? selectedMonth : null;
    const labels = data.months.map((month) => MONTH_NAMES[month.month - 1]);
    const production = data.months.map((month) => ({
      value: month.production_kwh,
      itemStyle: {
        color: month.month === highlight ? c.accent : c.accentDim,
        borderRadius: [3, 3, 0, 0] as [number, number, number, number],
      },
    }));

    const option: EChartsOption = {
      animationDuration: 250,
      textStyle: { fontFamily: FONT, color: c.text },
      grid: { left: 52, right: 24, top: 56, bottom: 28 },
      legend: {
        top: 0,
        left: 0,
        right: 0,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
        data: ["Production", "Design reference"],
      },
      tooltip: {
        ...tooltipBase(c),
        formatter: (params: unknown) => {
          const month = data.months[tooltipIndex(params)];
          if (!month) return "";
          return [
            `<div style="color:${c.muted};font-size:11px;margin-bottom:3px">${formatMonthShort(month.month)} ${data.year}</div>`,
            row("Production", formatKwh(month.production_kwh, 2), c.muted),
            row("Design", formatKwh(month.reference_kwh, 3), c.muted),
          ].join("");
        },
      },
      xAxis: {
        type: "category",
        data: labels,
        axisLine: { lineStyle: { color: c.border } },
        axisTick: { show: false },
        axisLabel: axisLabel(c.muted),
      },
      yAxis: {
        type: "value",
        name: "kWh",
        nameTextStyle: { color: c.muted, fontSize: 11, fontFamily: FONT },
        min: 0,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: axisLabel(c.muted),
        splitLine: splitLine(c.border),
      },
      series: [
        {
          id: "production",
          name: "Production",
          type: "bar",
          data: production,
          barMaxWidth: 36,
          emphasis: { focus: "series" },
        },
        {
          id: "design",
          name: "Design reference",
          type: "line",
          data: data.months.map((month) => month.reference_kwh),
          symbol: "none",
          lineStyle: { width: 1, type: "dashed", color: c.muted },
          itemStyle: { color: c.muted },
          z: 3,
        },
      ],
    };
    this.apply(option);
  }
}
