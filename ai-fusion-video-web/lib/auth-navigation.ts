// Keep confirmation brief; navigation does not depend on an animation event.
export const AUTH_SUCCESS_DURATION_MS = 300;

export function scheduleAuthCompletion(complete: () => void, reducedMotion: boolean) {
  const timer = setTimeout(complete, reducedMotion ? 0 : AUTH_SUCCESS_DURATION_MS);
  return () => clearTimeout(timer);
}

/** Only root-relative application URLs may cross the post-login navigation boundary. */
export function getPostLoginRedirect(value: string | null): string {
  const defaultPath = "/dashboard";
  if (!value?.startsWith("/") || value.startsWith("//") || /[\\\u0000-\u0020\u007f]/.test(value)) {
    return defaultPath;
  }

  const origin = "https://actzero.invalid";
  const target = new URL(value, origin);
  if (
    target.origin !== origin ||
    target.pathname.startsWith("//") ||
    /^\/(?:login|register|setup|forgot-password)(?:\/|$)/.test(target.pathname)
  ) {
    return defaultPath;
  }
  return `${target.pathname}${target.search}${target.hash}`;
}
