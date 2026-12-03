import { type Params } from "react-router";
import { api } from "../api/client";
import { actionProblem } from "./versus/actions";
import { actionEngineeringProblem } from "./engineering/actions";

/**
 * 题目页表单的分发，按 `kind` 选 action。
 *
 * 路由上只能挂一个 action，而两种题型的表单都 `POST` 到同一个地址。这里先问
 * 服务端这道题是哪一种，而不是信任表单里的隐藏字段——隐藏字段由客户端说了
 * 算，能把它骗进另一条分支。
 */
export async function actionProblemPage({ params, request }: { params: Params, request: Request }) {
    const id = params.id ?? '';
    if (!id) return null;
    const problem = await api.problems_id(id)
        .then(e => e.ok ? e.json() : null)
        .catch(() => null);
    if (problem?.kind === 'engineering') return await actionEngineeringProblem({ params, request });
    return await actionProblem({ params, request });
}
