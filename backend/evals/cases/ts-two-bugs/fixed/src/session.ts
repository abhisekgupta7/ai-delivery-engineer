export interface Session {
  userId: string;
  /** Expiry time in milliseconds since the Unix epoch. */
  expiresAt: number;
}

const SESSION_MS = 30 * 60 * 1000;

export function createSession(userId: string, now = Date.now()): Session {
  return { userId, expiresAt: now + SESSION_MS };
}

export function isExpired(session: Session, now = Date.now()): boolean {
  return now >= session.expiresAt;
}

/** Return how many whole minutes remain, for the "still there?" prompt. */
export function minutesLeft(session: Session, now = Date.now()): number {
  return Math.max(0, Math.floor((session.expiresAt - now) / 60_000));
}
