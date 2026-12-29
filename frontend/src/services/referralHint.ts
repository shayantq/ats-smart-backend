/** A per-tab navigation hint only. The server verifies ownership and consent. */
const key = "ats.referral.hint";
export function rememberReferral(job: string, code: string) {
  try {
    sessionStorage.setItem(
      key,
      JSON.stringify({ job, code, until: Date.now() + 72 * 3600000 }),
    );
  } catch {
    /* optional */
  }
}
export function referralHint(): { job: string; code: string } | undefined {
  try {
    const hint = JSON.parse(sessionStorage.getItem(key) || "null");
    if (
      hint?.until > Date.now() &&
      typeof hint.job === "string" &&
      /^[\w-]{22}$/.test(hint.code)
    )
      return hint;
  } catch {
    /* disabled storage */
  }
}
export function forgetReferral() {
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* optional */
  }
}
