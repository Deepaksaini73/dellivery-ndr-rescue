import { ApiClient, apiClient } from "@/lib/api/client";
import type {
  ShipmentDetailResponse,
  ShipmentListQuery,
  ShipmentListResponse,
  ShipmentTimelineItem,
} from "@/types/shipments";

export interface ReadApiOptions {
  signal?: AbortSignal;
  client?: ApiClient;
}

export function fetchShipments(
  query: ShipmentListQuery = {},
  options: ReadApiOptions = {},
): Promise<ShipmentListResponse> {
  const client = options.client ?? apiClient;
  const search = query.search?.trim();
  const reasonCode = query.reasonCode?.trim();
  const paymentMode = query.paymentMode?.trim();
  return client.get<ShipmentListResponse>("/api/v1/shipments", {
    query: {
      page: query.page ?? 1,
      per_page: query.perPage ?? 20,
      ...(search ? { search } : {}),
      ...(reasonCode ? { reason_code: reasonCode } : {}),
      ...(paymentMode ? { payment_mode: paymentMode } : {}),
    },
    signal: options.signal,
  });
}

export function fetchShipmentDetail(
  awb: string,
  options: ReadApiOptions = {},
): Promise<ShipmentDetailResponse> {
  const client = options.client ?? apiClient;
  return client.get<ShipmentDetailResponse>(
    `/api/v1/shipments/${encodeURIComponent(awb.trim())}`,
    { signal: options.signal },
  );
}

export function fetchShipmentTimeline(
  awb: string,
  options: ReadApiOptions = {},
): Promise<ShipmentTimelineItem[]> {
  const client = options.client ?? apiClient;
  return client.get<ShipmentTimelineItem[]>(
    `/api/v1/shipments/${encodeURIComponent(awb.trim())}/timeline`,
    { signal: options.signal },
  );
}
