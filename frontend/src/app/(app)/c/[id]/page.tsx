import { Suspense } from "react";

import { ConversationPage } from "@/components/conversation-page";

export default function Page() {
  // The id is only known at request time; everything around it prerenders.
  return (
    <Suspense fallback={null}>
      <ConversationPage />
    </Suspense>
  );
}
