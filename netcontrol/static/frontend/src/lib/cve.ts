const CVE_RE = /^CVE-\d{4}-\d{4,}$/;

/** The CVE's record on cve.org, or '' when the value is not a CVE ID. */
export function cveUrl(id: string): string {
  return CVE_RE.test(id) ? `https://www.cve.org/CVERecord?id=${id}` : '';
}
