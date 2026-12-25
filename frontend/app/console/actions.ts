"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import {
  ApiError,
  listOrganizations,
  ORGANIZATION_COOKIE,
  publishFix,
  TOKEN_COOKIE,
  type Organization,
  type PublishedFix,
} from "@/lib/api";

export interface SignInState {
  error?: string;
}

export async function signIn(
  _previous: SignInState,
  form: FormData,
): Promise<SignInState> {
  const token = String(form.get("token") ?? "").trim();
  const slug = String(form.get("organization") ?? "").trim();
  // Header values must not contain spaces or line breaks.
  if (!token || /\s/.test(token)) {
    return { error: "Paste the whole token, without spaces or line breaks." };
  }

  let organizations: Organization[];
  try {
    organizations = await listOrganizations(token);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    return {
      error:
        error.status === 401
          ? "That token is invalid or has expired."
          : error.message,
    };
  }
  const organization = slug
    ? organizations.find((item) => item.slug === slug)
    : organizations[0];
  if (!organization) {
    return {
      error: slug
        ? `You aren’t a member of “${slug}”.`
        : "This account has no organization yet. Create one first, as shown in the README.",
    };
  }

  const store = await cookies();
  const options = {
    httpOnly: true,
    sameSite: "strict",
    secure: process.env.NODE_ENV === "production",
    path: "/console",
  } as const;
  store.set(TOKEN_COOKIE, token, options);
  store.set(ORGANIZATION_COOKIE, organization.organization_id, options);
  redirect("/console");
}

export async function signOut() {
  const store = await cookies();
  for (const name of [TOKEN_COOKIE, ORGANIZATION_COOKIE]) {
    store.delete({ name, path: "/console" });
  }
  redirect("/console");
}

export interface PublishState {
  error?: string;
  published?: PublishedFix;
}

export async function approveFix(
  jobId: string,
): Promise<PublishState> {
  try {
    const published = await publishFix(jobId);
    return published
      ? { published }
      : { error: "Your session has expired. Sign in again." };
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    return { error: error.message };
  }
}
