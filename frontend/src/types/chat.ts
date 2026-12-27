export interface EvalMessageItem {
  text: string;
}

export interface EvalConversationCreateRequest {
  awb: string;
  tms_api_key: string;
}

export interface EvalConversationCreateResponse {
  conversation_id: string;
  messages: EvalMessageItem[];
}

export interface EvalMessageRequest {
  text: string;
}

export interface EvalMessageResponse {
  messages: EvalMessageItem[];
}

export type ChatMessageRole = "customer" | "agent" | "system";

export interface ChatBubbleMessage {
  id: string;
  role: ChatMessageRole;
  text: string;
  createdAt: string;
}

export interface EvalShipmentItemContext {
  name: string;
  qty: number | null;
}

export interface EvalWorkflowContext {
  active_intent: string | null;
  workflow_state: string | null;
  collected_date: string | null;
  collected_slot: string | null;
  missing_fields: string[];
  last_successful_action: string | null;
}

export interface EvalHistoryMessageItem {
  id: string;
  role: ChatMessageRole;
  text: string;
  created_at: string;
}

export interface EvalConversationContextResponse {
  conversation_id: string;
  awb: string;
  brand_name: string | null;
  customer_name: string | null;
  customer_phone_masked: string | null;
  city: string | null;
  pincode_masked: string | null;
  ndr_reason_code: string;
  courier_remark: string | null;
  attempt_no: number;
  payment_mode: string;
  cod_amount_inr: number | null;
  items: EvalShipmentItemContext[];
  detected_language: string | null;
  state: string;
  owner: string;
  workflow: EvalWorkflowContext;
  messages: EvalHistoryMessageItem[];
}
