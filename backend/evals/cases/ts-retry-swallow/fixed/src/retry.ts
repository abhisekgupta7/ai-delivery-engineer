/** Run a request again after a failure. Rejects if every attempt fails. */
export async function withRetry<T>(
  request: () => Promise<T>,
  attempts = 3,
): Promise<T> {
  let lastError: unknown;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      return await request();
    } catch (error) {
      lastError = error;
      console.warn(`Attempt ${attempt} of ${attempts} failed`, error);
    }
  }
  throw lastError;
}
