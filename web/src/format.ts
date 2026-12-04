const whole = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const one = new Intl.NumberFormat("en-GB", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const two = new Intl.NumberFormat("en-GB", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const three = new Intl.NumberFormat("en-GB", {
  minimumFractionDigits: 3,
  maximumFractionDigits: 3,
});

const dateFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});
const monthFormat = new Intl.DateTimeFormat("en-GB", {
  month: "long",
  year: "numeric",
  timeZone: "UTC",
});
const timeFormat = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

export const MONTH_NAMES = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
] as const;

export function isMissing(value: number | null | undefined): value is null | undefined {
  return value === null || value === undefined || Number.isNaN(value);
}

export function formatPowerValue(w: number | null): string {
  return isMissing(w) ? "—" : whole.format(Math.round(w));
}

export function formatPower(w: number | null): string {
  return isMissing(w) ? "—" : `${whole.format(Math.round(w))} W`;
}

export function formatPowerAxis(w: number): string {
  if (Math.abs(w) >= 1000) {
    return `${(w / 1000).toFixed(1)} kW`;
  }
  return `${whole.format(Math.round(w))} W`;
}

export function formatEnergyValue(kwh: number | null, digits?: number): string {
  if (isMissing(kwh)) return "—";
  if (digits === 0) return whole.format(kwh);
  if (digits === 1) return one.format(kwh);
  if (digits === 2) return two.format(kwh);
  if (digits === 3) return three.format(kwh);
  return Math.abs(kwh) < 1 ? three.format(kwh) : two.format(kwh);
}

export function formatKwh(kwh: number | null, digits?: number): string {
  const value = formatEnergyValue(kwh, digits);
  return value === "—" ? value : `${value} kWh`;
}

export function formatVoltage(v: number | null): string {
  return isMissing(v) ? "—" : v.toFixed(1);
}

export function formatCurrent(a: number | null): string {
  return isMissing(a) ? "—" : a.toFixed(2);
}

export function formatTemperature(c: number | null): string {
  return isMissing(c) ? "—" : whole.format(Math.round(c));
}

export function formatPercent(pct: number | null): string {
  return isMissing(pct) ? "—" : `${Math.round(pct)}%`;
}

export function formatAge(seconds: number | null): string {
  if (isMissing(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h`;
}

function parseIsoDate(iso: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return null;
  const date = new Date(`${iso}T12:00:00Z`);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatDate(iso: string): string {
  const date = parseIsoDate(iso);
  return date ? dateFormat.format(date) : iso;
}

export function formatMonth(monthIso: string): string {
  const date = parseIsoDate(`${monthIso}-01`);
  return date ? monthFormat.format(date) : monthIso;
}

export function formatMonthShort(month: number): string {
  return MONTH_NAMES[month - 1] ?? String(month);
}

export function formatTime(isoTimestamp: string | null): string {
  if (!isoTimestamp) return "—";
  const date = new Date(isoTimestamp);
  return Number.isNaN(date.getTime()) ? "—" : timeFormat.format(date);
}

export function addDays(iso: string, delta: number): string {
  const date = parseIsoDate(iso);
  if (!date) return iso;
  date.setUTCDate(date.getUTCDate() + delta);
  return date.toISOString().slice(0, 10);
}

export function isIsoDate(value: string): boolean {
  return parseIsoDate(value) !== null;
}

export function todayLocalIso(): string {
  const now = new Date();
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 10);
}

export function monthOf(dateIso: string): string {
  return dateIso.slice(0, 7);
}

export function yearOf(dateIso: string): number {
  return Number(dateIso.slice(0, 4));
}
