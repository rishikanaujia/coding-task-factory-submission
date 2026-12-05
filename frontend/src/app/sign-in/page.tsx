import { Suspense } from "react";
import type { Metadata } from "next";

import { DeploymentNotice } from "@/components/deployment-notice";
import { LogoIcon } from "@/components/icons";
import { SignInForm } from "@/components/sign-in-form";

export const metadata: Metadata = { title: "Sign in" };

export default function SignInPage() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-subtle px-4 py-8">
      <main className="flex w-full max-w-[400px] flex-col gap-5 rounded-card border border-line bg-surface p-8">
        <div className="flex items-center gap-2.5 text-accent">
          <LogoIcon size={26} />
          <span className="text-base font-semibold text-ink">Task Factory</span>
        </div>

        <div>
          <h1 className="m-0 text-[22px] font-semibold text-ink">Sign in</h1>
          <p className="mt-1 text-muted">
            Validated coding tasks from your own codebase.
          </p>
        </div>

        {/* The form reads the address bar, so it renders in the browser. */}
        <Suspense fallback={<div className="h-[212px]" />}>
          <SignInForm />
        </Suspense>

        <p className="m-0 border-t border-line pt-4 text-xs text-muted">
          Access is by invitation. Ask a workspace owner to invite you.
        </p>
        <DeploymentNotice />
      </main>
    </div>
  );
}
