import { type Params } from "react-router";
import { api } from "../api/client";

export async function actionProblem({ params, request }: { params: Params, request: Request }) {
    const formData = await request.formData();
    const code = formData.get('code');

    if (!params.id) return null;
    if (typeof code === 'string') return { type: 'submit', data: await api.problems_id_submission_put(params.id, code) };
    else return { type: 'match', data: await api.problems_id_match_post(params.id) };
}