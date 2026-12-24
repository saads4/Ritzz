"use client";

/** Sign in to RITZZ Core, or create the first account on a fresh install. */
import { useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/ritzz";
import { useToast } from "@/components/ToastProvider";

export default function LoginPage() {
  const router = useRouter();
  const toast = useToast();
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    try {
      if (mode === "signup") {
        await api.signup(email.trim(), name.trim(), password);
      } else {
        await api.login(email.trim(), password);
      }
      router.push("/");
      router.refresh();
    } catch (error) {
      toast.show(
        error instanceof Error ? error.message : "Could not reach RITZZ Core.",
        "error",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-1 items-center justify-center bg-(--surface-panel) px-6">
      <form onSubmit={submit} className="w-full max-w-sm">
        <h1 className="mb-1 text-[28px] font-semibold tracking-tight">RITZZ</h1>
        <p className="mb-8 text-[13px] text-(--text-secondary)">
          {mode === "login"
            ? "Sign in to your collaborative workspaces."
            : "Create an account to start a workspace."}
        </p>

        {mode === "signup" && (
          <Field
            label="Name"
            value={name}
            onChange={setName}
            autoComplete="name"
            required
          />
        )}
        <Field
          label="Email"
          type="email"
          value={email}
          onChange={setEmail}
          autoComplete="email"
          required
        />
        <Field
          label="Password"
          type="password"
          value={password}
          onChange={setPassword}
          autoComplete={mode === "login" ? "current-password" : "new-password"}
          required
          hint={mode === "signup" ? "At least 8 characters." : undefined}
        />

        <button
          type="submit"
          disabled={busy}
          className="mt-2 h-9 w-full rounded-md bg-(--accent) text-[13px] font-medium text-white transition hover:brightness-110 disabled:opacity-60"
        >
          {busy ? "Working…" : mode === "login" ? "Sign in" : "Create account"}
        </button>

        <button
          type="button"
          onClick={() => setMode(mode === "login" ? "signup" : "login")}
          className="mt-4 w-full text-[12px] text-(--text-secondary) hover:text-(--accent)"
        >
          {mode === "login"
            ? "No account yet? Create one"
            : "Already have an account? Sign in"}
        </button>
      </form>
    </div>
  );
}

function Field({
  label,
  value,
  onChange,
  type = "text",
  autoComplete,
  required,
  hint,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  autoComplete?: string;
  required?: boolean;
  hint?: string;
}) {
  return (
    <label className="mb-3 block">
      <span className="mb-1 block text-[12px] text-(--text-secondary)">{label}</span>
      <input
        type={type}
        value={value}
        required={required}
        autoComplete={autoComplete}
        onChange={(event) => onChange(event.target.value)}
        className="h-9 w-full rounded-md border border-(--border-hairline-strong) bg-white px-3 text-[13px] outline-none focus-visible:border-(--accent) dark:bg-white/[.06]"
      />
      {hint && <span className="mt-1 block text-[11px] text-(--text-tertiary)">{hint}</span>}
    </label>
  );
}
