import Link from "next/link";

import { MessagePage, actionClass } from "@/components/message-page";

export default function NotFound() {
  return (
    <MessagePage
      title="Page not found"
      action={
        <Link href="/" className={actionClass}>
          Go to Home
        </Link>
      }
    >
      There is nothing at this address. It may have been moved or removed, or
      the link may be wrong.
    </MessagePage>
  );
}
