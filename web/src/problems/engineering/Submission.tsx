import { Link, useLoaderData } from "react-router";
import { TableRow } from "../../ui/TableRow";
import type { EngineeringCase, EngineeringSubmissionDetail } from "./types";

/**
 * 一份工程题提交的详情：`/problem/:id/:track/submission/:sid`。
 *
 * 它**不是** versus 那个 `Submission.tsx`：那份是「一个程序打过的所有局」，
 * 这份是「一次评测的逐例结果」。两个页面像，但数据没有一处相同，共用一个
 * 组件反而要到处分支。
 *
 * 可见性（X24，`docs/api.md` §6）决定版面：
 * - **作者**看得到逐例结果（`cases`）和编译错误（`compileError`）；
 * - **其他人**只看到公开字段，`cases` 这个键根本不存在。
 *
 * 逐例结果的形态是页面自己的决定（契约只说「无序、可能不完整」）：
 * - 排序：按 `index`——契约明确说 `index` 是唯一可信的顺序；
 * - 一行一例，**不画分布图**：风格约定不要图表库，而几百行数字表已经
 *   能一眼扫出「哪几例是 0」；评测中缺的例**不补 0 行**，补了就成了
 *   「这例得 0 分」的假信息；
 * - 表上方一行写 `cases.length / casesTotal`，用**实际拿到的行数**而不是
 *   `casesDone` 计数器：两者在评测中可能差一拍（计数器先动、这一页是上一次
 *   取的），以看得见的行数为准，读者数一下就能对上。
 */
export default function EngineeringSubmissionPage() {
    const { submission, problem, id, track, sid } = useLoaderData() as {
        submission: EngineeringSubmissionDetail;
        problem?: { title?: string };
        id: string;
        track: string;
        sid: string;
    };

    if (!submission) return <h2>No submission</h2>;

    // 契约说 `cases` 在评测中「无序、可能不完整」。服务端其实已经排好序
    // 返回（`case_results` 的 `ORDER BY case_index`），但契约没承诺，客户端
    // 自己排一遍才不依赖实现细节。
    const cases: EngineeringCase[] | null = submission.cases
        ? [...submission.cases].sort((a, b) => a.index - b.index)
        : null;

    return (
        <div className="container">
            <h2>
                <Link to={`/problem/${id}/${track}`}>{problem?.title ?? id}</Link>
                {' · '}{track}
                {' · '}{submission.username}
            </h2>
            <div className="container lr-container">
                <div className="left-container">
                    {/* 抬头一行用 `cases.length`（拿到的行数）而不是 `casesDone`
                        计数器：评测中计数器可能先动一拍，以看得见的行数为准，
                        读者数一下就能对上。 */}
                    {cases && (
                        <>
                            <h4>Cases</h4>
                            <p>
                                {`${cases.length} / ${submission.casesTotal}`}
                                {'，'}失败 {submission.casesFailed} 例。
                                {submission.status === 'evaluating' && ' 评测还没结束，下面是已经回来的结果。'}
                            </p>
                            {/* 编译失败时一个例结果都没有（X25：探测例就挂了，
                                后面的例根本不创建），空表会被读成「全 0 分」。
                                那句话在右栏的编译器输出里。 */}
                            {cases.length === 0
                                ? <p>还没有逐例结果。</p>
                                : (
                                    <div className="div-table">
                                        <table>
                                            <thead>
                                                <tr>
                                                    <th>Index</th>
                                                    <th>Verdict</th>
                                                    <th>Score</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                {cases.map(c => (
                                                    <tr key={c.index}>
                                                        <th>{String(c.index)}</th>
                                                        <th>{c.verdict}</th>
                                                        <th>{c.score.toLocaleString()}</th>
                                                    </tr>
                                                ))}
                                            </tbody>
                                        </table>
                                    </div>
                                )}
                        </>
                    )}
                </div>
                <div className="right-container">
                    <h4>Information</h4>
                    <table>
                        <tbody>
                            <TableRow a='Sid' b={sid} />
                            <TableRow a='By' b={submission.username} />
                            <TableRow a='Status' b={submission.status} />
                            <TableRow a='Score' b={submission.score.toLocaleString()} />
                            <TableRow a='Cases' b={`${submission.casesDone} / ${submission.casesTotal}`} />
                            <TableRow a='Failed' b={String(submission.casesFailed)} />
                            {/* 系统测试三行只在当前提交上才有意义；其余是 null，
                                缺值写 `—`（§1.6），不写 0。 */}
                            <TableRow a='System test' b={submission.systemTest ?? '—'} />
                            <TableRow a='System test score' b={
                                submission.systemTestScore !== null
                                    ? submission.systemTestScore.toLocaleString()
                                    : '—'
                            } />
                            <TableRow a='Submitted' b={new Date(submission.submittedAt).toLocaleString()} />
                            <TableRow a='Language' b={submission.language} />
                            <TableRow a='Hash' b={submission.codeHash.substring(0, 14)} />
                            {/* 字节数保持服务端给的整数，不套 `formatBytes`：
                                「Length」在这里是协议字段的原值，套上 KiB/MiB
                                会多一层四舍五入。versus 的提交页同列也是原值。 */}
                            <TableRow a='Length' b={String(submission.sizeBytes)} />
                        </tbody>
                    </table>
                    {/* 编译错误原样给：服务端已经截到 4 KiB，客户端不再截、
                        不做语法高亮——它是编译器输出，不是要读的代码。 */}
                    {submission.compileError !== null && (
                        <pre>{submission.compileError}</pre>
                    )}
                </div>
            </div>
            {/* `cases` 缺席只可能是「不是作者」——非作者连这个键都拿不到
                （X24）。逐例表格在左栏；这句话说的是它为什么不在，
                所以放页尾、横跨两栏，不占任何一栏的位置。 */}
            {!cases && <p>逐例结果只有作者本人可见。</p>}
        </div>
    );
}
