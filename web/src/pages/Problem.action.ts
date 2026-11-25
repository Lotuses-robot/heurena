import { type Params } from "react-router";
import { api } from "../api/client";

export async function actionProblem({ params, request }: { params: Params, request: Request }) {
    const formData = await request.formData();
    const type = formData.get('type');
    const code = formData.get('code');
    const track = formData.get('track');
    const language = formData.get('language');

    if (!params.id || !track || typeof track !== 'string') return null;
    if (type === 'submit' && typeof code === 'string') return { type: 'submit', data: await api.problems_id_tracks_id_submission_put(params.id, track, code, typeof language === 'string' ? language : 'python').then(e => e.json()) };
    else if (type === 'match') return { type: 'match', data: await api.problems_id_tracks_id_match_post(params.id, track).then(e => e.json()) };
    return null;
}