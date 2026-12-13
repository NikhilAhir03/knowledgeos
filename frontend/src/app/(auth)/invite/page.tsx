import { Suspense } from "react";

import { AuthFrame } from "@/components/auth-frame";
import { InviteForm } from "@/components/auth-forms";

export const metadata = { title: "Join an organization | KnowledgeOS" };

export default function InvitePage() {
  return (
    <AuthFrame title="Join your organization">
      {/* The token comes from the URL, which is only known at request time. */}
      <Suspense fallback={null}>
        <InviteForm />
      </Suspense>
    </AuthFrame>
  );
}
