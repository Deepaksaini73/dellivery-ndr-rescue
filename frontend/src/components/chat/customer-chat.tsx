"use client";

import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Eye,
  EyeOff,
  Loader2,
  Mic,
  MicOff,
  Package,
  RotateCcw,
  Send,
  ShieldCheck,
  Truck,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  fetchEvalConversationContext,
  sendEvalMessage,
  startEvalConversation,
} from "@/lib/api/chat";
import { ApiError } from "@/lib/api/errors";
import {
  getSafeChatErrorMessage,
  validateChatMessage,
  validateChatSetup,
} from "@/lib/chat/validation";
import type { ChatBubbleMessage, EvalConversationContextResponse } from "@/types/chat";

// Stores ONLY the opaque non-secret conversation UUID for refresh persistence.
// NEVER stores tms_api_key or any customer PII in browser storage.
const CHAT_CONVERSATION_STORAGE_KEY = "ndr_chat_conversation_id";

function formatLanguageDisplay(code: string | null | undefined): string {
  switch ((code ?? "").toLowerCase()) {
    case "en":
      return "English";
    case "hi":
      return "Hindi";
    case "hinglish":
      return "Hinglish";
    case "ta":
      return "Tamil";
    default:
      return "Auto / Pending";
  }
}

function readSavedConversationId(): string | null {
  try {
    const raw = window.sessionStorage.getItem(CHAT_CONVERSATION_STORAGE_KEY)?.trim();
    return raw ? raw : null;
  } catch {
    return null;
  }
}

function saveConversationId(id: string | null): void {
  try {
    if (id) {
      window.sessionStorage.setItem(CHAT_CONVERSATION_STORAGE_KEY, id);
    } else {
      window.sessionStorage.removeItem(CHAT_CONVERSATION_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors (private browsing / restricted environments).
  }
}

function formatBubbleTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString("en-IN", {
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return "";
  }
}

function getNextValidIstDeliveryDates(): Array<{ iso: string; label: string }> {
  const istOffsetMs = 5.5 * 60 * 60 * 1000;
  const nowIst = new Date(Date.now() + istOffsetMs);
  const year = nowIst.getUTCFullYear();
  const month = nowIst.getUTCMonth();
  const day = nowIst.getUTCDate();
  const labelFmt = new Intl.DateTimeFormat("en-IN", {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
  const results: Array<{ iso: string; label: string }> = [];
  for (let offset = 0; offset <= 3 && results.length < 3; offset++) {
    const d = new Date(Date.UTC(year, month, day + offset));
    if (d.getUTCDay() === 0) {
      continue; // Exclude Sunday
    }
    const iso = d.toISOString().slice(0, 10);
    results.push({ iso, label: labelFmt.format(d) });
  }
  return results;
}

function makeMessageId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

type VoiceLangCode = "en-IN" | "hi-IN";

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionEventLike {
  readonly results: {
    readonly length: number;
    [index: number]: SpeechRecognitionResultLike;
  };
}

interface SpeechRecognitionErrorEventLike {
  readonly error: string;
}

interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onstart: (() => void) | null;
  onend: (() => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") {
    return null;
  }
  const win = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

function mapVoiceError(code: string): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Microphone permission blocked. Allow mic access in browser settings or type your message.";
    case "no-speech":
      return "No speech detected — tap the mic and speak clearly.";
    case "audio-capture":
      return "No microphone found on this device.";
    case "network":
      return "Voice recognition network error. Check connection or type your message.";
    case "aborted":
      return "";
    default:
      return "Voice input stopped unexpectedly. Please retry or type your message.";
  }
}

export function CustomerChat() {
  const [awb, setAwb] = useState("");
  const [tmsApiKey, setTmsApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);

  const [conversationId, setConversationId] = useState<string | null>(null);
  const [activeAwb, setActiveAwb] = useState<string | null>(null);
  const [contextData, setContextData] = useState<EvalConversationContextResponse | null>(null);
  const [showContextDetails, setShowContextDetails] = useState(true);
  const [restoring, setRestoring] = useState(false);
  const [messages, setMessages] = useState<ChatBubbleMessage[]>([]);
  const [draft, setDraft] = useState("");

  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const [setupErrors, setSetupErrors] = useState<{ awb?: string; tmsApiKey?: string }>({});
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [voiceSupported, setVoiceSupported] = useState(false);
  const [voiceListening, setVoiceListening] = useState(false);
  const [voiceLang, setVoiceLang] = useState<VoiceLangCode>("en-IN");
  const [voiceStatus, setVoiceStatus] = useState<string | null>(null);

  useEffect(() => {
    setHydrated(true);
    setVoiceSupported(getSpeechRecognitionCtor() !== null);
  }, []);

  // Synchronous guards prevent accidental double-POSTs before React re-renders.
  const startLockRef = useRef(false);
  const sendLockRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const threadEndRef = useRef<HTMLDivElement | null>(null);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const voiceBaseDraftRef = useRef("");

  const stopVoiceInput = useCallback((abort = false) => {
    const rec = recognitionRef.current;
    recognitionRef.current = null;
    if (rec) {
      rec.onstart = null;
      rec.onresult = null;
      rec.onerror = null;
      rec.onend = null;
      try {
        if (abort) {
          rec.abort();
        } else {
          rec.stop();
        }
      } catch {
        // Ignore already-stopped recognition errors.
      }
    }
    setVoiceListening(false);
  }, []);

  const loadContext = useCallback(async (id: string, restoreMessages: boolean) => {
    try {
      const ctx = await fetchEvalConversationContext(id);
      setContextData(ctx);
      setActiveAwb(ctx.awb);
      if (restoreMessages) {
        setConversationId(ctx.conversation_id);
        setMessages(
          ctx.messages.map((m) => ({
            id: m.id,
            role: m.role,
            text: m.text,
            createdAt: m.created_at,
          })),
        );
      }
      return true;
    } catch (error) {
      if (restoreMessages) {
        if (error instanceof ApiError && error.status === 404) {
          saveConversationId(null);
        } else if (error instanceof ApiError && !error.isAborted) {
          setBannerError(getSafeChatErrorMessage(error.status, error.message));
        } else if (!(error instanceof ApiError)) {
          setBannerError("Unable to restore your active conversation right now. Please retry.");
        }
      }
      return false;
    }
  }, []);

  // Restore active conversation on page reload (opaque conversation_id only — zero keys stored!).
  useEffect(() => {
    const savedId = readSavedConversationId();
    if (!savedId) return;
    let active = true;
    setRestoring(true);
    void loadContext(savedId, true).finally(() => {
      if (active) setRestoring(false);
    });
    return () => {
      active = false;
    };
  }, [loadContext]);

  useEffect(() => {
    threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, sending]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      stopVoiceInput(true);
    };
  }, [stopVoiceInput]);

  const toggleVoiceInput = () => {
    if (voiceListening) {
      stopVoiceInput(false);
      setVoiceStatus("Voice captured — review and press Send.");
      return;
    }
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setVoiceSupported(false);
      setVoiceStatus(
        "Voice input is not supported in this browser. Try Chrome or Edge, or type your message.",
      );
      return;
    }
    setBannerError(null);
    voiceBaseDraftRef.current = draft.trim();

    const recognition = new Ctor();
    recognition.lang = voiceLang;
    recognition.interimResults = true;
    recognition.continuous = false;
    recognition.maxAlternatives = 1;

    recognition.onstart = () => {
      setVoiceListening(true);
      setVoiceStatus(
        voiceLang === "hi-IN"
          ? "Listening (हिंदी) — speak now, then review before sending…"
          : "Listening (EN / Hinglish) — speak now, then review before sending…",
      );
    };

    recognition.onresult = (event) => {
      let transcript = "";
      for (let i = 0; i < event.results.length; i++) {
        const alt = event.results[i]?.[0];
        if (alt?.transcript) {
          transcript += alt.transcript;
        }
      }
      const cleaned = transcript.trim();
      const base = voiceBaseDraftRef.current;
      setDraft(base && cleaned ? `${base} ${cleaned}` : cleaned || base);
    };

    recognition.onerror = (event) => {
      const msg = mapVoiceError(event.error);
      setVoiceStatus(msg || null);
      recognitionRef.current = null;
      setVoiceListening(false);
    };

    recognition.onend = () => {
      recognitionRef.current = null;
      setVoiceListening(false);
      setVoiceStatus((prev) =>
        prev && prev.startsWith("Listening")
          ? "Captured — review text above and tap Send."
          : prev,
      );
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
    } catch {
      recognitionRef.current = null;
      setVoiceListening(false);
      setVoiceStatus("Unable to start microphone. Please retry or type your message.");
    }
  };

  const handleStartConversation = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (startLockRef.current || starting) {
      return;
    }

    const validation = validateChatSetup(awb, tmsApiKey);
    if (!validation.valid || !validation.awb || !validation.tmsApiKey) {
      setSetupErrors(validation.errors);
      return;
    }

    setSetupErrors({});
    setBannerError(null);
    startLockRef.current = true;
    setStarting(true);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const res = await startEvalConversation(
        { awb: validation.awb, tms_api_key: validation.tmsApiKey },
        { signal: controller.signal },
      );

      // Clear raw TMS key from React state immediately after conversation setup succeeds.
      setTmsApiKey("");
      setShowKey(false);
      setConversationId(res.conversation_id);
      setActiveAwb(validation.awb);
      saveConversationId(res.conversation_id);
      void loadContext(res.conversation_id, false);

      const nowIso = new Date().toISOString();
      if (res.messages.length > 0) {
        setMessages(
          res.messages.map((item, idx) => ({
            id: makeMessageId(`agent-init-${idx}`),
            role: "agent",
            text: item.text,
            createdAt: nowIso,
          })),
        );
      } else {
        setMessages([
          {
            id: makeMessageId("sys-init"),
            role: "system",
            text: "Conversation started. No automated greeting was sent for this shipment (it may already be opted out).",
            createdAt: nowIso,
          },
        ]);
      }
    } catch (error) {
      if (error instanceof ApiError && error.isAborted) {
        return;
      }
      if (error instanceof ApiError) {
        setBannerError(getSafeChatErrorMessage(error.status, error.message));
      } else {
        setBannerError("Unable to start the conversation right now. Please retry.");
      }
    } finally {
      startLockRef.current = false;
      setStarting(false);
    }
  };

  const submitMessage = async (overrideText?: string) => {
    if (!conversationId || sendLockRef.current || sending) {
      return;
    }
    const check = validateChatMessage(overrideText ?? draft);
    if (!check.valid || !check.text) {
      setBannerError(check.error ?? "Type a message before sending.");
      return;
    }

    const outgoingText = check.text;
    const customerMsgId = makeMessageId("cust");
    stopVoiceInput(true);
    setVoiceStatus(null);
    setBannerError(null);
    sendLockRef.current = true;
    setSending(true);
    setDraft("");
    setMessages((prev) => [
      ...prev,
      {
        id: customerMsgId,
        role: "customer",
        text: outgoingText,
        createdAt: new Date().toISOString(),
      },
    ]);

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const res = await sendEvalMessage(
        conversationId,
        { text: outgoingText },
        { signal: controller.signal },
      );
      void loadContext(conversationId, false);
      const nowIso = new Date().toISOString();
      if (res.messages.length > 0) {
        setMessages((prev) => [
          ...prev,
          ...res.messages.map((item, idx) => ({
            id: makeMessageId(`agent-${idx}`),
            role: "agent" as const,
            text: item.text,
            createdAt: nowIso,
          })),
        ]);
      } else {
        setMessages((prev) => [
          ...prev,
          {
            id: makeMessageId("sys-empty"),
            role: "system",
            text: "Message received. No automated reply was returned (for example, automation paused, human takeover, or opted out).",
            createdAt: nowIso,
          },
        ]);
      }
    } catch (error) {
      if (error instanceof ApiError && error.isAborted) {
        return;
      }
      // Remove the failed optimistic bubble and restore draft so retrying never duplicates it.
      setMessages((prev) => prev.filter((m) => m.id !== customerMsgId));
      setDraft(outgoingText);
      if (error instanceof ApiError) {
        setBannerError(getSafeChatErrorMessage(error.status, error.message));
      } else {
        setBannerError("Message could not be sent. Please retry.");
      }
    } finally {
      sendLockRef.current = false;
      setSending(false);
    }
  };

  const handleSendSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void submitMessage();
  };

  const handleTextareaKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitMessage();
    }
  };

  const handleReset = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    stopVoiceInput(true);
    setVoiceStatus(null);
    startLockRef.current = false;
    sendLockRef.current = false;
    setStarting(false);
    setSending(false);
    setConversationId(null);
    setActiveAwb(null);
    setContextData(null);
    saveConversationId(null);
    setMessages([]);
    setDraft("");
    setAwb("");
    setTmsApiKey("");
    setShowKey(false);
    setSetupErrors({});
    setBannerError(null);
  };

  const quickReplies = useMemo<Array<{ label: string; message: string }>>(() => {
    if (!conversationId) return [];
    const st = contextData?.state ?? "";
    if (st === "OPTED_OUT" || st === "HUMAN_HANDOFF") {
      return [];
    }
    const wf = contextData?.workflow;
    if (wf?.active_intent === "REATTEMPT_REQUEST") {
      if (!wf.collected_date) {
        const dateChips = getNextValidIstDeliveryDates().map((d) => ({
          label: `📅 ${d.label}`,
          message: `Please reschedule delivery to ${d.iso}`,
        }));
        return [...dateChips, { label: "👤 Talk to a human", message: "I want to talk to a human agent please" }];
      }
      if (!wf.collected_slot) {
        return [
          { label: "🌅 Morning", message: "Morning" },
          { label: "☀️ Afternoon", message: "Afternoon" },
          { label: "🌆 Evening", message: "Evening" },
          { label: "👤 Talk to a human", message: "I want to talk to a human agent please" },
        ];
      }
    }
    const items: Array<{ label: string; message: string }> = [
      { label: "📅 Reschedule delivery", message: "I want to reschedule my delivery" },
      { label: "📍 Update address", message: "I want to update my delivery address" },
    ];
    if ((contextData?.payment_mode ?? "").toUpperCase() !== "PREPAID") {
      items.push({ label: "💳 Pay online", message: "I want to switch to prepaid online payment" });
    }
    items.push(
      { label: "📦 What is my product?", message: "What is my product?" },
      { label: "👤 Talk to a human", message: "I want to talk to a human agent please" },
    );
    return items;
  }, [conversationId, contextData]);

  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-[#efeae2] px-3 py-4 sm:px-6 sm:py-8">
      <div className="flex h-[min(860px,calc(100vh-2rem))] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-black/10 bg-[#f7f5f0] shadow-lg">
        {/* WhatsApp-style Header */}
        <header className="flex items-center justify-between gap-3 bg-[#075e54] px-4 py-3 text-white">
          <div className="flex min-w-0 items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#128c7e]">
              <Truck className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-sm font-semibold sm:text-base">
                Dellivery Delivery Support
              </h1>
              <p className="truncate text-xs text-white/80">
                {conversationId && activeAwb
                  ? `Active AWB: ${activeAwb}`
                  : "English · हिंदी · Hinglish"}
              </p>
            </div>
          </div>

          {conversationId ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={handleReset}
              className="shrink-0 text-white hover:bg-white/15 hover:text-white"
            >
              <RotateCcw className="h-4 w-4" aria-hidden="true" />
              <span>New chat</span>
            </Button>
          ) : null}
        </header>

        {/* Error Banner */}
        {bannerError ? (
          <div
            role="alert"
            className="flex items-start gap-2 border-b border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-900 sm:text-sm"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" aria-hidden="true" />
            <span className="flex-1">{bannerError}</span>
          </div>
        ) : null}

        {/* Setup Screen OR Chat Thread */}
        {restoring ? (
          <main className="flex flex-1 items-center justify-center p-6">
            <div className="flex items-center gap-2 text-sm text-neutral-600">
              <Loader2 className="h-4 w-4 animate-spin text-[#075e54]" aria-hidden="true" />
              <span>Restoring active conversation…</span>
            </div>
          </main>
        ) : !conversationId ? (
          <main className="flex flex-1 flex-col justify-center overflow-y-auto px-5 py-6 sm:px-8">
            <div className="mx-auto w-full max-w-md rounded-xl border border-black/10 bg-white p-5 shadow-sm sm:p-6">
              <div className="mb-4 flex items-start gap-3">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#e7f6f2] text-[#075e54]">
                  <ShieldCheck className="h-5 w-5" aria-hidden="true" />
                </div>
                <div>
                  <h2 className="text-base font-semibold text-neutral-900">
                    Start Delivery Recovery Chat
                  </h2>
                  <p className="mt-0.5 text-xs text-neutral-600">
                    Enter your shipment AWB and evaluator-provided TMS API key to connect directly
                    to the real NDR backend.
                  </p>
                </div>
              </div>

              <form method="post" onSubmit={handleStartConversation} className="space-y-4" noValidate>
                <div className="space-y-1.5">
                  <label htmlFor="chat-awb" className="block text-xs font-medium text-neutral-800">
                    Shipment AWB
                  </label>
                  <Input
                    id="chat-awb"
                    name="awb"
                    type="text"
                    autoComplete="off"
                    placeholder="e.g. DL123456789"
                    value={awb}
                    disabled={starting}
                    onChange={(e) => setAwb(e.target.value)}
                    aria-invalid={Boolean(setupErrors.awb)}
                  />
                  {setupErrors.awb ? (
                    <p className="text-xs text-red-700">{setupErrors.awb}</p>
                  ) : null}
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="chat-tms-key" className="block text-xs font-medium text-neutral-800">
                    TMS API Key
                  </label>
                  <div className="relative">
                    <Input
                      id="chat-tms-key"
                      name="tms_api_key"
                      type={showKey ? "text" : "password"}
                      autoComplete="off"
                      spellCheck={false}
                      placeholder="Paste evaluator TMS API key"
                      value={tmsApiKey}
                      disabled={starting}
                      onChange={(e) => setTmsApiKey(e.target.value)}
                      aria-invalid={Boolean(setupErrors.tmsApiKey)}
                      className="pr-10"
                    />
                    <button
                      type="button"
                      onClick={() => setShowKey((prev) => !prev)}
                      aria-label={showKey ? "Hide API key" : "Show API key"}
                      className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 text-neutral-500 hover:text-neutral-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      {showKey ? (
                        <EyeOff className="h-4 w-4" aria-hidden="true" />
                      ) : (
                        <Eye className="h-4 w-4" aria-hidden="true" />
                      )}
                    </button>
                  </div>
                  {setupErrors.tmsApiKey ? (
                    <p className="text-xs text-red-700">{setupErrors.tmsApiKey}</p>
                  ) : null}
                </div>

                <p className="rounded-md bg-[#f0f7f4] px-3 py-2 text-[11px] leading-relaxed text-neutral-700">
                  Your TMS API key is kept strictly in memory, never stored in browser storage or
                  URLs, and cleared immediately once the chat starts or resets. Test sessions run in
                  isolated <code className="font-mono">is_eval</code> tenants so they never pollute
                  Operations Console KPIs.
                </p>

                <Button
                  type="submit"
                  disabled={starting || !hydrated}
                  className="w-full bg-[#075e54] text-white hover:bg-[#054c44]"
                >
                  {starting ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      <span>Starting conversation…</span>
                    </>
                  ) : (
                    <span>Start Chat</span>
                  )}
                </Button>
                <div className="pt-1 text-center">
                  <Link
                    href="/login"
                    className="text-xs font-medium text-[#075e54] hover:underline"
                  >
                    Open Operator Console →
                  </Link>
                </div>
              </form>
            </div>
          </main>
        ) : (
          <>
            {/* Verified Shipment Context Card (PII-minimized; never displays TMS key) */}
            {contextData ? (
              <section
                aria-label="Verified shipment context"
                className="border-b border-black/10 bg-white px-3 py-2 sm:px-4"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2 text-xs font-medium text-neutral-800">
                    <Package className="h-3.5 w-3.5 shrink-0 text-[#075e54]" aria-hidden="true" />
                    <span className="truncate">
                      {contextData.brand_name ?? "Shipment"} · {contextData.awb}
                    </span>
                    <span className="shrink-0 whitespace-nowrap rounded bg-[#e7f6f2] px-1.5 py-0.5 text-[10px] font-medium text-[#075e54]">
                      {contextData.payment_mode}
                      {contextData.cod_amount_inr !== null ? ` ₹${contextData.cod_amount_inr}` : ""}
                    </span>
                    {contextData.workflow.last_successful_action ? (
                      <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800">
                        Action verified: {contextData.workflow.last_successful_action}
                      </span>
                    ) : null}
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowContextDetails((v) => !v)}
                    className="inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-neutral-600 hover:bg-neutral-100"
                  >
                    <span>{showContextDetails ? "Hide details" : "Details"}</span>
                    {showContextDetails ? (
                      <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                    )}
                  </button>
                </div>

                {showContextDetails ? (
                  <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-[11px] text-neutral-700 sm:grid-cols-3">
                    <div>
                      <dt className="text-neutral-500">Customer name</dt>
                      <dd className="font-medium">
                        {contextData.customer_name ?? "Not stored (privacy)"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-neutral-500">Phone</dt>
                      <dd className="font-medium">
                        {contextData.customer_phone_masked ?? "Unavailable"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-neutral-500">Location</dt>
                      <dd className="truncate font-medium">
                        {contextData.city ?? "Unavailable"}
                        {contextData.pincode_masked ? ` · ${contextData.pincode_masked}` : ""}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-neutral-500">Language</dt>
                      <dd className="font-medium">
                        {formatLanguageDisplay(contextData.detected_language)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-neutral-500">Product / Items</dt>
                      <dd className="break-words font-medium">
                        {contextData.items.length > 0
                          ? contextData.items
                              .map((it) => (it.qty ? `${it.name} (x${it.qty})` : it.name))
                              .join(", ")
                          : "Unavailable"}
                      </dd>
                    </div>
                    <div className="col-span-2 sm:col-span-3">
                      <dt className="text-neutral-500">NDR Reason</dt>
                      <dd className="break-words font-medium">
                        {contextData.ndr_reason_code} (Attempt {contextData.attempt_no})
                        {contextData.courier_remark ? (
                          <span className="ml-1.5 font-normal text-neutral-600">
                            — {contextData.courier_remark}
                          </span>
                        ) : null}
                      </dd>
                    </div>
                    {contextData.workflow.active_intent ? (
                      <div className="col-span-2 sm:col-span-3">
                        <dt className="inline text-neutral-500">Active flow: </dt>
                        <dd className="inline font-medium text-[#075e54]">
                          {contextData.workflow.active_intent}
                          {contextData.workflow.collected_date
                            ? ` · date ${contextData.workflow.collected_date}`
                            : ""}
                          {contextData.workflow.collected_slot
                            ? ` · ${contextData.workflow.collected_slot}`
                            : ""}
                          {contextData.workflow.missing_fields.length > 0
                            ? ` · missing: ${contextData.workflow.missing_fields.join(", ")}`
                            : ""}
                        </dd>
                      </div>
                    ) : null}
                  </dl>
                ) : null}
              </section>
            ) : null}

            <main
              aria-label="Conversation messages"
              className="flex-1 space-y-2.5 overflow-y-auto px-3 py-4 sm:px-5"
              style={{
                backgroundImage:
                  "radial-gradient(rgba(7,94,84,0.06) 1px, transparent 1px)",
                backgroundSize: "18px 18px",
              }}
            >
              <div className="mx-auto mb-2 flex w-fit items-center gap-1.5 rounded-full bg-white/90 px-3 py-1 text-[11px] text-neutral-600 shadow-sm">
                <CheckCircle2 className="h-3.5 w-3.5 text-[#128c7e]" aria-hidden="true" />
                <span>Connected — real backend &amp; TMS validation active</span>
              </div>

              {messages.map((msg) => {
                if (msg.role === "system") {
                  return (
                    <div key={msg.id} className="flex justify-center">
                      <div className="max-w-[85%] rounded-lg bg-[#fff8dc] px-3 py-1.5 text-center text-xs text-neutral-700 shadow-sm">
                        {msg.text}
                      </div>
                    </div>
                  );
                }
                const isCustomer = msg.role === "customer";
                return (
                  <div
                    key={msg.id}
                    className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}
                  >
                    <div
                      className={`max-w-[82%] rounded-xl px-3.5 py-2 text-sm shadow-sm sm:max-w-[75%] ${
                        isCustomer
                          ? "rounded-tr-sm bg-[#dcf8c6] text-neutral-900"
                          : "rounded-tl-sm bg-white text-neutral-900"
                      }`}
                    >
                      <p className="whitespace-pre-wrap break-words leading-relaxed">{msg.text}</p>
                      <span className="mt-1 block text-right text-[10px] text-neutral-500">
                        {formatBubbleTime(msg.createdAt)}
                      </span>
                    </div>
                  </div>
                );
              })}

              {sending ? (
                <div className="flex justify-start" aria-live="polite">
                  <div className="inline-flex items-center gap-2 rounded-xl rounded-tl-sm bg-white px-3.5 py-2 text-xs text-neutral-600 shadow-sm">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-[#075e54]" aria-hidden="true" />
                    <span>Processing message…</span>
                  </div>
                </div>
              ) : null}

              <div ref={threadEndRef} />
            </main>

            {quickReplies.length > 0 ? (
              <div
                role="group"
                aria-label="Quick reply options"
                className="flex flex-wrap gap-1.5 border-t border-black/10 bg-[#f7f5f0] px-3 py-2 sm:px-4"
              >
                {quickReplies.map((chip) => (
                  <button
                    key={chip.label}
                    type="button"
                    disabled={sending}
                    onClick={() => void submitMessage(chip.message)}
                    className="rounded-full border border-[#128c7e]/40 bg-white px-3 py-1.5 text-xs font-medium text-[#075e54] shadow-sm transition-colors hover:bg-[#e7f6f2] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#128c7e] disabled:opacity-50"
                  >
                    {chip.label}
                  </button>
                ))}
              </div>
            ) : null}

            {voiceSupported || voiceStatus ? (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-black/10 bg-[#f7f5f0] px-3 py-1.5 text-[11px] text-neutral-600 sm:px-4">
                {voiceSupported ? (
                  <div className="inline-flex items-center gap-1" role="group" aria-label="Voice input language">
                    <span className="mr-0.5 text-neutral-500">Voice:</span>
                    <button
                      type="button"
                      disabled={sending || voiceListening}
                      aria-pressed={voiceLang === "en-IN"}
                      onClick={() => setVoiceLang("en-IN")}
                      className={`rounded-full px-2 py-0.5 font-medium transition-colors ${
                        voiceLang === "en-IN"
                          ? "bg-[#075e54] text-white"
                          : "border border-black/15 bg-white text-neutral-700 hover:bg-neutral-100"
                      } disabled:opacity-50`}
                    >
                      EN / Hinglish
                    </button>
                    <button
                      type="button"
                      disabled={sending || voiceListening}
                      aria-pressed={voiceLang === "hi-IN"}
                      onClick={() => setVoiceLang("hi-IN")}
                      className={`rounded-full px-2 py-0.5 font-medium transition-colors ${
                        voiceLang === "hi-IN"
                          ? "bg-[#075e54] text-white"
                          : "border border-black/15 bg-white text-neutral-700 hover:bg-neutral-100"
                      } disabled:opacity-50`}
                    >
                      हिंदी
                    </button>
                  </div>
                ) : null}
                {voiceStatus ? (
                  <span
                    aria-live="polite"
                    className={`min-w-0 truncate ${
                      voiceListening ? "font-medium text-red-700" : "text-neutral-600"
                    }`}
                  >
                    {voiceStatus}
                  </span>
                ) : null}
              </div>
            ) : null}

            <form
              method="post"
              onSubmit={handleSendSubmit}
              className="flex items-end gap-2 border-t border-black/10 bg-[#f0f0f0] px-3 py-2.5 sm:px-4"
            >
              <label htmlFor="chat-message-input" className="sr-only">
                Type a message in English, Hindi, or Hinglish
              </label>
              <textarea
                id="chat-message-input"
                name="message"
                rows={1}
                disabled={sending}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={handleTextareaKeyDown}
                placeholder="Type or tap mic (English, हिंदी, Hinglish)…"
                className="max-h-28 min-h-[44px] flex-1 resize-none rounded-2xl border border-black/15 bg-white px-4 py-2.5 text-sm text-neutral-900 placeholder:text-neutral-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#128c7e] disabled:opacity-60"
              />
              {voiceSupported ? (
                <Button
                  type="button"
                  size="icon"
                  disabled={sending}
                  onClick={toggleVoiceInput}
                  aria-label={voiceListening ? "Stop voice input" : "Start voice input"}
                  aria-pressed={voiceListening}
                  title={
                    voiceListening
                      ? "Stop listening"
                      : `Speak (${voiceLang === "hi-IN" ? "हिंदी" : "EN / Hinglish"})`
                  }
                  className={`h-10 w-10 shrink-0 rounded-full text-white ${
                    voiceListening
                      ? "animate-pulse bg-red-600 hover:bg-red-700"
                      : "bg-[#128c7e] hover:bg-[#0e7266]"
                  }`}
                >
                  {voiceListening ? (
                    <MicOff className="h-4 w-4" aria-hidden="true" />
                  ) : (
                    <Mic className="h-4 w-4" aria-hidden="true" />
                  )}
                </Button>
              ) : null}
              <Button
                type="submit"
                size="icon"
                disabled={sending || !draft.trim()}
                aria-label="Send message"
                className="h-10 w-10 shrink-0 rounded-full bg-[#075e54] text-white hover:bg-[#054c44]"
              >
                {sending ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Send className="h-4 w-4" aria-hidden="true" />
                )}
              </Button>
            </form>
          </>
        )}
      </div>
    </div>
  );
}
