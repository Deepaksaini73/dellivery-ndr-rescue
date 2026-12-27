import type { Metadata } from "next";

import { CustomerChat } from "@/components/chat/customer-chat";

export const metadata: Metadata = {
  title: "Customer Delivery Support — Dellivery NDR Rescue",
  description:
    "Multilingual delivery recovery web chat (English, Hindi, Hinglish) backed by real TMS APIs.",
};

export default function CustomerChatPage() {
  return <CustomerChat />;
}
