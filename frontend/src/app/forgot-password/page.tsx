import type { Metadata } from "next";

import { LogoIcon } from "@/components/icons";
import { ForgotPassword } from "@/components/password-reset";

export const metadata: Metadata = {
  title: "Forgot your password",
  // A reset link's secret is in the address's fragment, which is never
  // sent. This keeps the rest of the address from other sites too.
  referrer: "no-referrer",
};

export default function Page() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-subtle px-4 py-8">
      <main className="flex w-full max-w-[440px] flex-col gap-5 rounded-card border border-line bg-surface p-8">
        <div className="flex items-center gap-2.5 text-accent">
          <LogoIcon size={26} />
          <span className="text-base font-semibold text-ink">Task Factory</span>
        </div>
        <h1 className="m-0 text-[22px] font-semibold text-ink">Forgot your password</h1>
        <ForgotPassword />
      </main>
    </div>
  );
}
