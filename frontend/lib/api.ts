import "server-only";
import { cookies } from "next/headers";

const API_URL = `${process.env.BACKEND_URL ?? "http://localhost:8000"}/api/v1`;

export const TOKEN_COOKIE = "ade_token";
export const ORGANIZATION_COOKIE = "ade_organization";

export interface Organization {
  organization_id: string;
  slug: string;
  role: string;
}

export interface JobSummary {
  job_id: string;
  status: string;
  repository: string;
  pull_number: number | null;
  target_ref: string | null;
  source_commit_sha: string;
  trigger: "pull_request" | "ci_failure";
  findings: number;
  has_proposed_fix: boolean;
  created_at: string;
}

interface ReviewFinding {
  title: string;
  severity: string;
  file_path: string;
  line_start: number;
  explanation: string;
}

interface DiagnosisFinding {
  title: string;
  severity: string;
  root_cause: string;
}

export interface Job {
  job_id: string;
  status: string;
  created_at: string;
  report: {
    repository: string;
    source_commit_sha: string;
    outcomes: Record<string, { status: string; message: string | null }>;
    review_report: {
      pull_request_number: number;
      summary: string;
      findings: ReviewFinding[];
    } | null;
    ci_report: { summary: string; findings: DiagnosisFinding[] } | null;
    patch_proposal: {
      target_ref: string;
      summary: string;
      files: { file_path: string; unified_diff: string }[];
    } | null;
  } | null;
}

export interface PublishedFix {
  pull_number: number;
  url: string;
  created: boolean;
}

/** A failed request, with a message that is safe to show. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null,
  ) {
    super(message);
  }
}

async function request<T>(
  path: string,
  token: string,
  organizationId?: string,
  method = "GET",
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      method,
      cache: "no-store",
      headers: {
        Authorization: `Bearer ${token}`,
        ...(organizationId && { "X-Organization-ID": organizationId }),
      },
    });
  } catch {
    throw new ApiError("The backend can’t be reached. Check that it’s running.", null);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      typeof body?.detail === "string"
        ? body.detail
        : `The backend returned an error (${response.status}).`,
      response.status,
    );
  }
  return response.json();
}

export function listOrganizations(token: string): Promise<Organization[]> {
  return request("/platform/organizations", token);
}

async function readSession() {
  const store = await cookies();
  const token = store.get(TOKEN_COOKIE)?.value;
  const organizationId = store.get(ORGANIZATION_COOKIE)?.value;
  return token && organizationId ? { token, organizationId } : null;
}

/** Call the API as the signed-in person. Returns null when signed out. */
async function requestWithSession<T>(
  path: string,
  method?: string,
): Promise<T | null> {
  const session = await readSession();
  if (!session) return null;
  try {
    return await request<T>(path, session.token, session.organizationId, method);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

export function listJobs() {
  return requestWithSession<JobSummary[]>("/delivery/jobs");
}

export function getJob(id: string) {
  return requestWithSession<Job>(`/delivery/jobs/${encodeURIComponent(id)}`);
}

export function publishFix(id: string) {
  return requestWithSession<PublishedFix>(
    `/delivery/jobs/${encodeURIComponent(id)}/publish-fix`,
    "POST",
  );
}
