import type {
  Coverage,
  DailyResponse,
  Health,
  MonthlyResponse,
  Realtime,
  YearlyResponse,
} from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    signal,
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new ApiError(response.status, `HTTP ${response.status} for ${path}`);
  }
  return (await response.json()) as T;
}

export const api = {
  realtime: (signal?: AbortSignal) => getJson<Realtime>("/api/realtime", signal),
  daily: (date: string, signal?: AbortSignal) =>
    getJson<DailyResponse>(`/api/daily?date=${encodeURIComponent(date)}`, signal),
  monthly: (month: string, signal?: AbortSignal) =>
    getJson<MonthlyResponse>(`/api/monthly?month=${encodeURIComponent(month)}`, signal),
  yearly: (year: number, signal?: AbortSignal) =>
    getJson<YearlyResponse>(`/api/yearly?year=${year}`, signal),
  coverage: (signal?: AbortSignal) => getJson<Coverage>("/api/coverage", signal),
  health: (signal?: AbortSignal) => getJson<Health>("/api/health", signal),
};
