import { type Params } from "react-router";
import { api } from "../../api/client";
import type { EngineeringSubmission, EngineeringSubmitError } from "./types";

/**
 * Engineering's submit action: `PUT …/tracks/{track}/mysubmission` with
 * `{"code", "language"}`.
 *
 * **JSON, not multipart.** Engineering has no `model.bin` channel (X10): a
 * `model` part is a `400 model_not_supported`. Sending JSON is also what makes
 * the 409 bodies readable — see below.
 *
 * **Returns a shape, never throws** (风格约定 §3.4). One render path: the form
 * either gets a receipt or an `{error: {...}}`. Everything a person can act on
 * is kept: the 409 `evaluation_in_progress` body carries `submissionId` and
 * `casesDone` *inside* `error` (contract §三 ①), and those two numbers are the
 * only way the message can say how far the blocking run has got without a
 * second request the server is currently refusing to let through.
 *
 * `casesTotal` is kept too, because the contract's example has it — but
 * `engineering/api.py`'s `submit` only puts `submissionId`/`casesDone` on the
 * exception, so it is legitimately absent. The page treats it as optional.
 *
 * **The status code is 201, not versus's 200.** Nothing here branches on it:
 * `res.ok` covers both, which is the point — a client that hard-coded 200
 * would call a successful engineering submit a failure (docs/api.md §3).
 */
export type EngineeringActionResult =
    | { type: 'submit', track: string, data: EngineeringSubmission | EngineeringSubmitError }
    | null;

/** The `{error}` half of the union above — a receipt has no `error` key. */
export function isEngineeringSubmitError(
    data: EngineeringSubmission | EngineeringSubmitError,
): data is EngineeringSubmitError {
    return typeof data === 'object' && data !== null && 'error' in data;
}

export async function actionEngineeringProblem({ params, request }: { params: Params, request: Request }) {
    const formData = await request.formData();
    const track = formData.get('track');
    const code = formData.get('code');
    const language = formData.get('language');

    if (!params.id || !track || typeof track !== 'string') return null;
    if (typeof code !== 'string') return null;

    const res = await api.problems_id_tracks_id_submission_put(
        params.id, track, code, typeof language === 'string' ? language : 'python',
    );
    const json = await res.json().catch(() => null);
    if (!res.ok) {
        // `code` is the stable identifier; `message` is for a person. The
        // page branches on `code` (each one gets its own Chinese sentence) and
        // never shows `message` — the server's wording is a fallback, not the
        // interface's.
        const error = json?.error ?? {};
        console.warn('engineering submit failed', res.status, error.code);
        // `track` rides back with the receipt for the same reason versus's
        // action carries it: a receipt belongs to the track it was made on,
        // and the page must not show it after the track changes.
        return {
            type: 'submit',
            track,
            data: {
                error: {
                    code: error.code ?? 'http_error',
                    message: error.message,
                    submissionId: error.submissionId,
                    casesDone: error.casesDone,
                    casesTotal: error.casesTotal,
                },
            },
        } satisfies EngineeringActionResult;
    }
    return { type: 'submit', track, data: json } satisfies EngineeringActionResult;
}
