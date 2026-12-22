// The URLs of the Monitoring -> Services details. A detail is a query
// parameter of the list that holds it, so Back from it returns to the list:
// a service `/monitoring/services?service=<id>`, a probe
// `/monitoring/services/probes?probe=<id>`, a path test
// `/monitoring/services/path-tests?path_test=<id>`.

export const SERVICES_PATH = '/monitoring/services';
export const PROBES_PATH = '/monitoring/services/probes';
export const PATH_TESTS_PATH = '/monitoring/services/path-tests';

/** `?service=<id>` on the Services list. */
export const SERVICE_PARAM = 'service';
/** `?probe=<id>` on the Probes list. */
export const PROBE_PARAM = 'probe';
/** `?path_test=<id>` on the Path tests list. */
export const PATH_TEST_PARAM = 'path_test';

/** A detail id from the URL: a positive whole number, else null. */
export function parseDetailId(value: string | null | undefined): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

function detailPath(base: string, param: string, id: number | string | null | undefined): string {
  const parsed = parseDetailId(id == null ? null : String(id));
  return parsed == null ? base : `${base}?${param}=${parsed}`;
}

/** The detail of one service (its list when the id is not a valid one). */
export function servicePath(id: number | string | null | undefined): string {
  return detailPath(SERVICES_PATH, SERVICE_PARAM, id);
}

/** The detail of one probe (its list when the id is not a valid one). */
export function probePath(id: number | string | null | undefined): string {
  return detailPath(PROBES_PATH, PROBE_PARAM, id);
}

/** The detail of one path test (its list when the id is not a valid one). */
export function pathTestPath(id: number | string | null | undefined): string {
  return detailPath(PATH_TESTS_PATH, PATH_TEST_PARAM, id);
}
