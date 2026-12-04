export type StatusKind = "ok" | "warn" | "error";
export type RealtimeState = "live" | "stale" | "offline";

export interface Realtime {
  timestamp: string | null;
  timestamp_unix: number | null;
  status_code: number | null;
  status: string | null;
  status_kind: StatusKind | null;
  state: RealtimeState;
  age_seconds: number | null;
  generator_voltage_v: number | null;
  generator_current_a: number | null;
  generator_power_w: number | null;
  grid_voltage_v: number | null;
  grid_current_a: number | null;
  delivered_power_w: number | null;
  device_temperature_c: number | null;
  daily_yield_kwh: number | null;
  reference_kwh_today: number;
  inverter_type: string;
  lifetime_kwh: number | null;
  lifetime_running_hours: string | null;
}

export interface DailyPoint {
  time: string;
  power_w: number | null;
  pv_power_w: number | null;
  temperature_c: number | null;
  energy_kwh: number | null;
}

export interface DaySummary {
  energy_kwh: number;
  peak_power_w: number | null;
  pv_peak_w: number | null;
}

export interface DailyResponse {
  date: string;
  resolution_seconds: number;
  points: DailyPoint[];
  summary: DaySummary | null;
  reference_kwh: number;
  reference_month_kwh: number;
}

export interface MonthlyDay {
  date: string;
  production_kwh: number | null;
  reference_kwh: number;
  peak_power_w: number | null;
}

export interface MonthlyResponse {
  month: string;
  days: MonthlyDay[];
  reference_daily_kwh: number;
  reference_month_kwh: number;
  total_kwh: number;
}

export interface YearlyMonth {
  month: number;
  production_kwh: number | null;
  reference_kwh: number;
}

export interface YearlyResponse {
  year: number;
  months: YearlyMonth[];
  total_kwh: number;
  reference_total_kwh: number;
}

export interface Coverage {
  first_day: string | null;
  last_day: string | null;
}

export interface HealthSerial {
  enabled: boolean;
  connected: boolean;
  last_frame_at: string | null;
  last_frame_age_seconds: number | null;
  last_error: string | null;
  frames_total: number;
  frames_invalid: number;
}

export interface Health {
  status: string;
  version: string;
  today: string;
  serial: HealthSerial;
  db: {
    path: string;
    size_bytes: number;
    first_day: string | null;
    last_day: string | null;
    measurements: number;
  };
  disk_free_bytes: number;
}
