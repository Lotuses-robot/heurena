import { useLoaderData } from "react-router";
import type { ProblemDetail } from "./shared/types";
import VersusProblem from "./versus/Problem";
import EngineeringProblem from "./engineering/Problem";

/**
 * 按 `kind` 选题目页。这是唯一同时 import 两套题型的文件；两边互不 import，
 * 加第三种题型只改这里。
 *
 * 为什么不写进 `Problem.tsx`：两种题型共用一个路由和一份 loader，但页面没有
 * 共用部分（对战题是匹配 + 对局流 + Elo，工程题是提交 + 评测进度 + 分数榜）。
 * 合在一起，每个文件都要先问「这是哪种题」。
 */
export default function ProblemPage() {
    const data = useLoaderData() as { problem: ProblemDetail };
    if (data.problem?.kind === 'engineering') return <EngineeringProblem />;
    return <VersusProblem />;
}
