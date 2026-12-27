export interface ChatSetupValidationResult {
  valid: boolean;
  awb?: string;
  tmsApiKey?: string;
  errors: {
    awb?: string;
    tmsApiKey?: string;
  };
}

export function validateChatSetup(rawAwb: string, rawKey: string): ChatSetupValidationResult {
  const awb = rawAwb.trim();
  const tmsApiKey = rawKey.trim();
  const errors: ChatSetupValidationResult["errors"] = {};

  if (!awb) {
    errors.awb = "Enter the shipment AWB number.";
  } else if (awb.length > 64) {
    errors.awb = "AWB must be 64 characters or fewer.";
  }

  if (!tmsApiKey) {
    errors.tmsApiKey = "Enter the evaluator-provided TMS API key.";
  }

  const valid = !errors.awb && !errors.tmsApiKey;
  return valid ? { valid: true, awb, tmsApiKey, errors } : { valid: false, errors };
}

export function validateChatMessage(rawText: string): {
  valid: boolean;
  text?: string;
  error?: string;
} {
  const text = rawText.trim();
  if (!text) {
    return { valid: false, error: "Type a message before sending." };
  }
  if (text.length > 4000) {
    return { valid: false, error: "Messages must be 4,000 characters or fewer." };
  }
  return { valid: true, text };
}

export function getSafeChatErrorMessage(status: number | undefined, fallback: string): string {
  switch (status) {
    case 401:
      return "TMS API key was rejected. Check the key and try again.";
    case 404:
      return "No open NDR found for that AWB, or the conversation expired.";
    case 422:
      return "Please check the entered values and try again.";
    case 429:
      return "Too many requests right now. Please wait a moment and retry.";
    case 502:
    case 503:
    case 504:
      return "Unable to reach the delivery service right now. Please retry shortly.";
    default:
      return fallback;
  }
}
