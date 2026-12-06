import "@fontsource-variable/inter";
import "./styles.css";

import { api } from "./api";
import { DailyChart, MonthlyChart, YearlyChart } from "./charts";
import {
  addDays,
  formatAge,
  formatCurrent,
  formatDate,
  formatEnergyValue,
  formatKwh,
  formatMonth,
  formatPercent,
  formatPowerAxis,
  formatPowerValue,
  formatTemperature,
  formatVoltage,
  isIsoDate,
  monthOf,
  todayLocalIso,
  yearOf,
} from "./format";
import { chevronLeftIcon, chevronRightIcon, sunIcon } from "./icons";
import type {
  Coverage,
  DailyResponse,
  Health,
  MonthlyResponse,
  Realtime,
  YearlyResponse,
} from "./types";

function byId<T extends HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`missing #${id}`);
  return node as T;
}

const cards = byId("live-cards");
const banner = byId("offline-banner");
const statusPill = byId("status-pill");
const statusState = byId("status-state");
const statusDetail = byId("status-detail");
const statusCardIcon = byId("status-card-icon");
const dateInput = byId<HTMLInputElement>("date-input");
const prevButton = byId<HTMLButtonElement>("prev-day");
const nextButton = byId<HTMLButtonElement>("next-day");
const todayButton = byId<HTMLButtonElement>("today-button");
const dayLabel = byId("day-label");
const daySummary = byId("day-summary");
const dailyTitle = byId("daily-title");
const monthlyTitle = byId("monthly-title");
const yearlyTitle = byId("yearly-title");
const monthlyCaption = byId("monthly-caption");
const yearlyCaption = byId("yearly-caption");
const progress = byId("daily-energy-progress");
const progressBar = byId("daily-energy-bar");

byId("brand-icon").innerHTML = sunIcon;
prevButton.innerHTML = chevronLeftIcon;
nextButton.innerHTML = chevronRightIcon;

const dailyChart = new DailyChart(byId("daily-chart"), byId("daily-empty"));
const monthlyChart = new MonthlyChart(byId("monthly-chart"), byId("monthly-empty"));
const yearlyChart = new YearlyChart(byId("yearly-chart"), byId("yearly-empty"));

interface State {
  date: string | null;
  today: string | null;
  realtime: Realtime | null;
  daily: DailyResponse | null;
  monthly: MonthlyResponse | null;
  yearly: YearlyResponse | null;
  coverage: Coverage | null;
  health: Health | null;
}

const state: State = {
  date: null,
  today: null,
  realtime: null,
  daily: null,
  monthly: null,
  yearly: null,
  coverage: null,
  health: null,
};

let realtimeTimer: number | undefined;
let chartsTimer: number | undefined;
let chartsAbort: AbortController | null = null;
let dailyAbort: AbortController | null = null;
let realtimeFailures = 0;
let realtimeOk = false;
let chartsOk = true;
let lastDailyFetch = 0;

const REALTIME_BACKOFF = [10_000, 20_000, 30_000, 60_000];

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

function setText(id: string, value: string): void {
  byId(id).textContent = value;
}

function updateBanner(): void {
  const ok = realtimeOk && chartsOk;
  banner.hidden = ok;
  if (!ok) {
    banner.textContent = "Connection lost — retrying";
    statusPill.classList.remove("live", "stale");
    statusPill.classList.add("offline");
    statusState.textContent = "Offline";
    statusDetail.textContent = "Connection lost — retrying";
  }
}

function renderStatus(): void {
  const realtime = state.realtime;
  statusPill.classList.remove("live", "stale", "offline");
  if (!realtime) {
    statusPill.classList.add("offline");
    statusState.textContent = "Connecting";
    statusDetail.textContent = "Waiting for data…";
    return;
  }
  statusPill.classList.add(realtime.state);
  statusState.textContent =
    realtime.state === "live"
      ? "Live"
      : realtime.state === "stale"
        ? "Stale"
        : "Offline";
  if (!realtime.timestamp) {
    statusDetail.textContent = "Waiting for data…";
    return;
  }
  const age = `Updated ${formatAge(realtime.age_seconds)} ago`;
  statusDetail.textContent = realtime.status
    ? `${age} · ${realtime.status}`
    : age;
}

function renderStatusCard(): void {
  const realtime = state.realtime;
  statusCardIcon.classList.remove("icon-green", "icon-red");
  if (!realtime) {
    setText("inverter-status", "—");
    setText("inverter-status-detail", "Waiting for data…");
    return;
  }
  if (!realtime.timestamp) {
    setText("inverter-status", "—");
    setText("inverter-status-detail", "No frame yet");
    return;
  }
  const stateLabel =
    realtime.state === "live"
      ? "Live"
      : realtime.state === "stale"
        ? "Stale"
        : "Offline";
  const code =
    realtime.status_code === null ? "" : `Code ${realtime.status_code} · `;
  setText("inverter-status", realtime.status ?? "Unknown status");
  setText("inverter-status-detail", `${code}${stateLabel}`);
  if (realtime.status_kind === "ok") statusCardIcon.classList.add("icon-green");
  if (realtime.status_kind === "error") statusCardIcon.classList.add("icon-red");
}

function renderStatusUnavailable(): void {
  setText("inverter-status", "Connection lost");
  setText("inverter-status-detail", "Retrying…");
  statusCardIcon.classList.remove("icon-green");
  statusCardIcon.classList.add("icon-red");
}

function renderRealtime(): void {
  const realtime = state.realtime;
  if (!realtime) return;
  cards.classList.remove("loading");

  setText("delivered-power", formatPowerValue(realtime.delivered_power_w));
  setText("generator-power", formatPowerValue(realtime.generator_power_w));
  setText("grid-voltage", formatVoltage(realtime.grid_voltage_v));
  setText("grid-current", formatCurrent(realtime.grid_current_a));
  setText("generator-voltage", formatVoltage(realtime.generator_voltage_v));
  setText("generator-current", formatCurrent(realtime.generator_current_a));
  setText("temperature", formatTemperature(realtime.device_temperature_c));
  setText(
    "lifetime-energy",
    formatEnergyValue(realtime.lifetime_kwh, 1),
  );

  const dailyKwh = realtime.daily_yield_kwh;
  setText("daily-energy", formatEnergyValue(dailyKwh, 2));
  const reference = realtime.reference_kwh_today;
  const pct =
    dailyKwh !== null && reference > 0 ? (dailyKwh / reference) * 100 : null;
  const width = pct === null ? 0 : Math.min(100, Math.max(0, pct));
  progressBar.style.width = `${width}%`;
  progress.setAttribute("aria-valuenow", String(Math.round(width)));
  setText(
    "daily-energy-caption",
    pct === null
      ? `Design ${formatKwh(reference, 2)}`
      : `${formatPercent(pct)} of ${formatKwh(reference, 2)}`,
  );

  renderStatus();
  renderStatusCard();
}

function summaryHtml(data: DailyResponse): string {
  if (!data.summary) return "No data for this day.";
  const summary = data.summary;
  const peak =
    summary.peak_power_w === null ? "—" : formatPowerAxis(summary.peak_power_w);
  const pct =
    data.reference_kwh > 0
      ? (summary.energy_kwh / data.reference_kwh) * 100
      : null;
  let pctHtml = "";
  if (pct !== null) {
    const cls = pct >= 100 ? "pct-success" : pct >= 80 ? "pct-warning" : "pct-muted";
    pctHtml = ` · <span class="${cls}">${formatPercent(pct)}</span>`;
  }
  return `${formatKwh(summary.energy_kwh, 2)} produced · peak ${peak} · design ${formatKwh(data.reference_kwh, 2)}${pctHtml}`;
}

function renderDaily(): void {
  const data = state.daily;
  if (!data) return;
  dailyTitle.textContent = `Power & energy — ${formatDate(data.date)}`;
  dailyChart.render(data);
  daySummary.innerHTML = summaryHtml(data);
}

function renderMonthly(): void {
  const data = state.monthly;
  if (!data) return;
  monthlyTitle.textContent = `Daily production — ${formatMonth(data.month)}`;
  monthlyChart.render(data, state.date);
  monthlyCaption.textContent = `Produced ${formatKwh(data.total_kwh, 1)} · Design ${formatKwh(data.reference_month_kwh, 1)}`;
}

function renderYearly(): void {
  const data = state.yearly;
  if (!data) return;
  yearlyTitle.textContent = `Monthly production — ${data.year}`;
  yearlyChart.render(data, state.date);
  yearlyCaption.textContent = `Produced ${formatKwh(data.total_kwh, 0)}`;
}

function chartDelay(): number {
  return state.date !== null && state.date === state.today ? 60_000 : 300_000;
}

async function refreshCharts(): Promise<void> {
  const date = state.date;
  if (!date) return;
  chartsAbort?.abort();
  const controller = new AbortController();
  chartsAbort = controller;
  try {
    const [daily, monthly, yearly] = await Promise.all([
      api.daily(date, controller.signal),
      api.monthly(monthOf(date), controller.signal),
      api.yearly(yearOf(date), controller.signal),
    ]);
    if (state.date !== date) return;
    state.daily = daily;
    state.monthly = monthly;
    state.yearly = yearly;
    lastDailyFetch = Date.now();
    chartsOk = true;
    updateBanner();
    renderDaily();
    renderMonthly();
    renderYearly();
  } catch (error) {
    if (isAbort(error)) return;
    chartsOk = false;
    updateBanner();
  }
}

async function refreshDaily(): Promise<void> {
  const date = state.date;
  if (!date) return;
  dailyAbort?.abort();
  const controller = new AbortController();
  dailyAbort = controller;
  try {
    const daily = await api.daily(date, controller.signal);
    if (state.date !== date) return;
    state.daily = daily;
    lastDailyFetch = Date.now();
    chartsOk = true;
    updateBanner();
    renderDaily();
  } catch (error) {
    if (isAbort(error)) return;
    chartsOk = false;
    updateBanner();
  }
}

function maybeRefreshDaily(): void {
  if (state.date !== state.today) return;
  if (Date.now() - lastDailyFetch < 30_000) return;
  void refreshDaily();
}

function scheduleCharts(delay: number): void {
  window.clearTimeout(chartsTimer);
  if (document.hidden) return;
  chartsTimer = window.setTimeout(async () => {
    await refreshCharts();
    scheduleCharts(chartDelay());
  }, delay);
}

async function refreshRealtime(): Promise<void> {
  try {
    const realtime = await api.realtime();
    state.realtime = realtime;
    realtimeFailures = 0;
    realtimeOk = true;
    updateBanner();
    renderRealtime();
    maybeRefreshDaily();
  } catch (error) {
    if (isAbort(error)) return;
    realtimeFailures += 1;
    realtimeOk = false;
    cards.classList.remove("loading");
    renderStatusUnavailable();
    updateBanner();
  }
}

function scheduleRealtime(delay: number): void {
  window.clearTimeout(realtimeTimer);
  if (document.hidden) return;
  realtimeTimer = window.setTimeout(async () => {
    await refreshRealtime();
    const index = Math.min(Math.max(realtimeFailures - 1, 0), REALTIME_BACKOFF.length - 1);
    scheduleRealtime(REALTIME_BACKOFF[index]);
  }, delay);
}

function updateDateBounds(): void {
  dateInput.max = state.today ?? "";
  dateInput.min = state.coverage?.first_day ?? "";
  const atToday = state.date !== null && state.date === state.today;
  nextButton.disabled = atToday;
  todayButton.disabled = atToday;
}

async function setDate(next: string, updateUrl = true): Promise<void> {
  state.date = next;
  dateInput.value = next;
  updateDateBounds();
  dayLabel.textContent = formatDate(next);
  daySummary.textContent = "Loading…";
  dailyTitle.textContent = `Power & energy — ${formatDate(next)}`;
  monthlyTitle.textContent = `Daily production — ${formatMonth(monthOf(next))}`;
  yearlyTitle.textContent = `Monthly production — ${yearOf(next)}`;
  if (updateUrl) {
    const url = new URL(window.location.href);
    if (next === state.today) {
      url.searchParams.delete("date");
    } else {
      url.searchParams.set("date", next);
    }
    history.replaceState(null, "", url);
  }
  await refreshCharts();
  scheduleCharts(chartDelay());
}

prevButton.addEventListener("click", () => {
  if (!state.date) return;
  void setDate(addDays(state.date, -1));
});

nextButton.addEventListener("click", () => {
  if (!state.date || !state.today) return;
  const next = addDays(state.date, 1);
  if (next <= state.today) void setDate(next);
});

todayButton.addEventListener("click", () => {
  if (state.today) void setDate(state.today);
});

dateInput.addEventListener("change", () => {
  const value = dateInput.value;
  if (isIsoDate(value) && (!state.today || value <= state.today)) {
    void setDate(value);
  } else {
    dateInput.value = state.date ?? "";
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    window.clearTimeout(realtimeTimer);
    window.clearTimeout(chartsTimer);
    return;
  }
  scheduleRealtime(0);
  scheduleCharts(0);
});

async function bootstrap(): Promise<void> {
  try {
    const health = await api.health();
    state.health = health;
    state.today = health.today;
  } catch (error) {
    if (isAbort(error)) return;
    realtimeOk = false;
    updateBanner();
  }
  try {
    state.coverage = await api.coverage();
  } catch (error) {
    if (isAbort(error)) return;
  }
  const today = state.today ?? todayLocalIso();
  state.today = today;
  const requested = new URLSearchParams(window.location.search).get("date");
  const initial =
    requested && isIsoDate(requested) && requested <= today ? requested : today;
  await setDate(initial, requested !== null);
  scheduleRealtime(0);
}

void bootstrap();

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((error) => {
      console.warn("service worker registration failed", error);
    });
  });
}
