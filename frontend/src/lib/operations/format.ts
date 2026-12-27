import type {
  ConversationMessageResponse,
  ConversationOwner,
  ConversationStateCode,
  DispatchStatus,
  MessagePurpose,
  MessageSenderType,
} from "@/types/conversations";
import type {
  ActionStatus,
  ActionVerificationStatus,
  ShipmentTimelineItem,
} from "@/types/shipments";

export type BadgeVariant =
  | "default"
  | "secondary"
  | "outline"
  | "success"
  | "warning"
  | "error";

export const CONVERSATION_STATE_OPTIONS: readonly {
  value: ConversationStateCode;
  label: string;
}[] = [
  { value: "NDR_CREATED", label: "NDR Created" },
  { value: "CONTACT_PENDING", label: "Contact Pending" },
  { value: "WAITING_FOR_CUSTOMER", label: "Waiting for Customer" },
  { value: "COLLECTING_INFORMATION", label: "Collecting Info" },
  { value: "VALIDATING_INFORMATION", label: "Validating Info" },
  { value: "ACTION_PENDING", label: "Action Pending" },
  { value: "ACTION_IN_PROGRESS", label: "Action In Progress" },
  { value: "HUMAN_HANDOFF", label: "Human Handoff" },
  { value: "RESOLVED", label: "Resolved" },
  { value: "NO_REPLY", label: "No Reply" },
  { value: "OPTED_OUT", label: "Opted Out" },
  { value: "RTO_CONFIRMED", label: "RTO Confirmed" },
  { value: "CLOSED", label: "Closed" },
] as const;

export const CONVERSATION_OWNER_OPTIONS: readonly {
  value: ConversationOwner;
  label: string;
}[] = [
  { value: "AI", label: "AI" },
  { value: "HUMAN", label: "Human" },
] as const;

export const PAYMENT_MODE_OPTIONS: readonly {
  value: string;
  label: string;
}[] = [
  { value: "COD", label: "COD" },
  { value: "PREPAID", label: "Prepaid" },
] as const;

const VALID_STATES = new Set<string>(
  CONVERSATION_STATE_OPTIONS.map((o) => o.value),
);
const VALID_OWNERS = new Set<string>(["AI", "HUMAN"]);

/** Determine whether a sidebar item should be marked active (supports nested detail routes). */
export function isNavItemActive(
  href: string,
  status: "ready" | "planned",
  pathname: string,
): boolean {
  if (status !== "ready") {
    return false;
  }
  if (href === "/") {
    return pathname === "/";
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function formatCodAmount(amount: number | null | undefined): string {
  if (amount === null || amount === undefined || !Number.isFinite(amount)) {
    return "—";
  }
  return `₹${new Intl.NumberFormat("en-IN").format(amount)}`;
}

/**
 * Execution status badge — intentionally kept SEPARATE from verification status.
 * SUCCEEDED alone never implies verified outcome or physical delivery.
 */
export function getActionExecutionBadge(status: ActionStatus): {
  label: string;
  variant: BadgeVariant;
  stageNote: string;
} {
  switch (status) {
    case "PENDING":
      return {
        label: "Requested (Pending)",
        variant: "outline",
        stageNote: "Action requested and waiting for execution.",
      };
    case "IN_PROGRESS":
      return {
        label: "In Progress",
        variant: "default",
        stageNote: "TMS instruction execution is currently in progress.",
      };
    case "SUCCEEDED":
      return {
        label: "Executed (Succeeded)",
        variant: "secondary",
        stageNote:
          "TMS write returned success. Check verification status separately — this does not confirm physical delivery.",
      };
    case "UNKNOWN":
      return {
        label: "Outcome Unknown",
        variant: "warning",
        stageNote:
          "Write outcome is ambiguous and pending reconciliation or review.",
      };
    case "FAILED":
      return {
        label: "Failed",
        variant: "error",
        stageNote: "TMS instruction execution failed.",
      };
    case "SUPERSEDED":
      return {
        label: "Superseded",
        variant: "outline",
        stageNote: "Replaced by a newer action revision.",
      };
  }
}

/**
 * Independent verification status badge.
 * `null` / missing verification is rendered honestly as unavailable (never VERIFIED).
 */
export function getActionVerificationBadge(
  status: ActionVerificationStatus | null | undefined,
): {
  label: string;
  variant: BadgeVariant;
  explanation: string;
} {
  if (!status) {
    return {
      label: "Verification unavailable",
      variant: "outline",
      explanation: "No independent verification status was provided.",
    };
  }
  switch (status) {
    case "VERIFIED":
      return {
        label: "Verified (TMS)",
        variant: "success",
        explanation:
          "TMS instruction outcome verified — not proof of physical doorstep delivery.",
      };
    case "RECONCILED_FROM_READ":
      return {
        label: "Reconciled from Read",
        variant: "success",
        explanation:
          "Confirmed via follow-up TMS shipment read — not physical delivery confirmation.",
      };
    case "MANUALLY_VERIFIED":
      return {
        label: "Manually Verified",
        variant: "success",
        explanation:
          "Manually verified by an authorized reviewer — not physical delivery confirmation.",
      };
    case "MISMATCH":
      return {
        label: "Verification Mismatch",
        variant: "error",
        explanation:
          "Observed TMS state did not match the requested instruction.",
      };
    case "UNVERIFIED":
      return {
        label: "Unverified",
        variant: "warning",
        explanation: "Independent outcome verification is not yet confirmed.",
      };
  }
}

export function getConversationStateBadge(state: ConversationStateCode): {
  label: string;
  variant: BadgeVariant;
} {
  switch (state) {
    case "RESOLVED":
      return { label: "Resolved", variant: "success" };
    case "HUMAN_HANDOFF":
      return { label: "Human Handoff", variant: "warning" };
    case "OPTED_OUT":
      return { label: "Opted Out", variant: "error" };
    case "RTO_CONFIRMED":
      return { label: "RTO Confirmed", variant: "error" };
    case "NO_REPLY":
      return { label: "No Reply", variant: "outline" };
    case "CLOSED":
      return { label: "Closed", variant: "secondary" };
    default:
      return {
        label: state
          .replaceAll("_", " ")
          .toLowerCase()
          .replace(/\b\w/g, (c) => c.toUpperCase()),
        variant: "outline",
      };
  }
}

export function getOwnerBadge(owner: ConversationOwner): {
  label: string;
  variant: BadgeVariant;
} {
  return owner === "HUMAN"
    ? { label: "Human", variant: "warning" }
    : { label: "AI", variant: "secondary" };
}

export function getSenderLabel(sender: MessageSenderType): string {
  switch (sender) {
    case "customer":
      return "Customer";
    case "ai":
      return "AI Agent";
    case "human":
      return "Operator";
    case "system":
      return "System";
  }
}

export function getPurposeLabel(purpose: MessagePurpose): string {
  return purpose
    .replaceAll("_", " ")
    .toLowerCase()
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function getDispatchStatusBadge(
  status: DispatchStatus | null,
): { label: string; variant: BadgeVariant } | null {
  if (!status) {
    return null;
  }
  switch (status) {
    case "DISPATCHED":
      return { label: "Dispatched", variant: "success" };
    case "UNKNOWN_DISPATCH":
      return { label: "Dispatch Unknown", variant: "warning" };
    case "DISPATCH_FAILED":
      return { label: "Dispatch Failed", variant: "error" };
    case "CANCELLED_BY_TAKEOVER":
      return { label: "Cancelled (Takeover)", variant: "outline" };
    case "CANCELLED_BY_OPT_OUT":
      return { label: "Cancelled (Opt-out)", variant: "error" };
    default:
      return {
        label: status
          .replaceAll("_", " ")
          .toLowerCase()
          .replace(/\b\w/g, (c) => c.toUpperCase()),
        variant: "outline",
      };
  }
}

/**
 * Project a timeline item strictly onto its 5 backend-hardened allowlisted fields.
 * Never reads or forwards `summary` or `metadata_json`.
 */
export function sanitizeTimelineItem(
  item: ShipmentTimelineItem,
): ShipmentTimelineItem {
  return {
    id: String(item.id),
    event_type: String(item.event_type),
    description:
      typeof item.description === "string" && item.description.trim()
        ? item.description
        : "Recorded shipment event.",
    actor:
      typeof item.actor === "string" && item.actor.trim()
        ? item.actor
        : "unknown",
    created_at: String(item.created_at),
  };
}

/**
 * Project a conversation message strictly onto its declared safe fields.
 * Never reads `body_raw` or arbitrary metadata.
 */
export function sanitizeConversationMessage(
  msg: ConversationMessageResponse,
): ConversationMessageResponse {
  return {
    id: String(msg.id),
    sender_type: msg.sender_type,
    message_purpose: msg.message_purpose,
    text: typeof msg.text === "string" ? msg.text : null,
    language: typeof msg.language === "string" ? msg.language : null,
    dispatch_status: msg.dispatch_status ?? null,
    token_cost_inr: msg.token_cost_inr ?? null,
    created_at: String(msg.created_at),
  };
}

export function formatRedactedMessageText(text: string | null): {
  content: string;
  isWithheld: boolean;
} {
  if (text === null || text.trim() === "") {
    return {
      content: "Message text unavailable or redacted for PII protection.",
      isWithheld: true,
    };
  }
  return { content: text, isWithheld: false };
}

export function parsePositivePage(raw: string | null): number {
  if (!raw) return 1;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed >= 1 ? parsed : 1;
}

export function parseShipmentListParams(params: URLSearchParams) {
  return {
    page: parsePositivePage(params.get("page")),
    search: (params.get("search") ?? "").trim(),
    reasonCode: (params.get("reason_code") ?? "").trim(),
    paymentMode: (params.get("payment_mode") ?? "").trim().toUpperCase(),
  };
}

export function buildShipmentListSearchParams(input: {
  page: number;
  search: string;
  reasonCode: string;
  paymentMode: string;
}): string {
  const sp = new URLSearchParams();
  if (input.page > 1) sp.set("page", String(input.page));
  if (input.search.trim()) sp.set("search", input.search.trim());
  if (input.reasonCode.trim()) sp.set("reason_code", input.reasonCode.trim());
  if (input.paymentMode.trim()) {
    sp.set("payment_mode", input.paymentMode.trim().toUpperCase());
  }
  const str = sp.toString();
  return str ? `?${str}` : "";
}

export function parseConversationListParams(params: URLSearchParams): {
  page: number;
  state: ConversationStateCode | undefined;
  owner: ConversationOwner | undefined;
} {
  const rawState = (params.get("state") ?? "").trim().toUpperCase();
  const rawOwner = (params.get("owner") ?? "").trim().toUpperCase();
  return {
    page: parsePositivePage(params.get("page")),
    state: VALID_STATES.has(rawState)
      ? (rawState as ConversationStateCode)
      : undefined,
    owner: VALID_OWNERS.has(rawOwner)
      ? (rawOwner as ConversationOwner)
      : undefined,
  };
}

export function buildConversationListSearchParams(input: {
  page: number;
  state?: ConversationStateCode;
  owner?: ConversationOwner;
}): string {
  const sp = new URLSearchParams();
  if (input.page > 1) sp.set("page", String(input.page));
  if (input.state) sp.set("state", input.state);
  if (input.owner) sp.set("owner", input.owner);
  const str = sp.toString();
  return str ? `?${str}` : "";
}
