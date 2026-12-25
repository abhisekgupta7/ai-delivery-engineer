"use client";

import { useActionState } from "react";
import { signIn } from "./actions";

const field =
  "mt-2 block w-full border border-ink/40 bg-white px-4 py-3 font-mono text-sm";

export function SignInForm() {
  const [state, action, pending] = useActionState(signIn, {});
  return (
    <form action={action} className="mt-8 max-w-xl space-y-6">
      <label className="block">
        Access token
        <input
          name="token"
          type="password"
          required
          autoComplete="off"
          aria-describedby="token-help"
          className={field}
        />
      </label>
      <p id="token-help" className="-mt-4 text-sm text-muted">
        On your own machine, <code>python scripts/dev_oidc.py</code> prints one.
      </p>
      <label className="block">
        Organization (optional)
        <input
          name="organization"
          autoComplete="organization"
          placeholder="my-team"
          className={field}
        />
      </label>
      <button
        disabled={pending}
        className="rounded-full bg-ink px-7 py-3 font-serif text-lg italic text-paper transition-opacity hover:opacity-80 disabled:opacity-50"
      >
        {pending ? "Signing in…" : "Sign in"}
      </button>
      <p role="alert" className="text-accent-text">
        {state.error}
      </p>
    </form>
  );
}
