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

/** Return a session that lasts the full period again, unless it has expired. */
export function renewSession(session: Session, now = Date.now()): Session {
  return isExpired(session, now)
    ? session
    : createSession(session.userId, now);
}
