import { Suspense } from "react";
import type { Metadata } from "next";

import { TaskSetVersionPage } from "@/components/task-sets/task-sets";

export const metadata: Metadata = { title: "Task sets" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <TaskSetVersionPage />
    </Suspense>
  );
}
