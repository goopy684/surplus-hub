import type { Metadata } from "next";
import { LegalDocumentView } from "../../components/LegalDocumentView";

export const metadata: Metadata = {
  title: "취소·환불 정책 - 자투리",
  description: "자투리 안전결제 취소·환불 정책",
};

export default function RefundPolicyPage() {
  return <LegalDocumentView kind="refund" />;
}
