import { REFUND_POLICY } from "@repo/core";
import { LegalDocumentView } from "../../components/LegalDocumentView";

export default function RefundPolicyScreen() {
  return <LegalDocumentView document={REFUND_POLICY} />;
}
