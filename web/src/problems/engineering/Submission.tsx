import { Link, useLoaderData } from "react-router";
import { TableRow } from "../../ui/TableRow";
import type { EngineeringCase, EngineeringSubmissionDetail } from "./types";

/**
 * 一块词表计数排好序、算好占比的一行。
 *
 * `share` 是「这个词的计数占该批次已结算例数的比例」，**不是饼图那种份额**：
 * 一例可以带多个词，所以各行相加可以超过 1。分母只在该批次真的结算过例时才有，
 * 拿不到就是 `null`——宁可不显示，也不编一个分母。
 */
type TagRow = {
    tag: string;
    count: number;
    share: number | null;
};

/**
 * 排序：计数降序，同数按词名字典序。
 *
 * 字典序那一档是为了**稳定**：服务端返回的是 JSON 对象，键序不保证，只按计数排
 * 会让同数的两行在两次渲染之间换位置，读者以为数据变了。降序也顺便让第一行就是
 * 条长的基准（`<progress max>` 取它）。
 */
function tagRows(data: Record<string, number>, settled: number | null): TagRow[] {
    return Object.entries(data)
        .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
        .map(([tag, count]) => ({
            tag,
            count,
            share: settled !== null && settled > 0 ? count / settled : null,
        }));
}

/**
 * 一批实例的词表分布：一词一行，词名 + 条 + 计数。
 *
 * **条长按该块内最大计数归一化**，不按总例数：一眼要看的是「哪个词最多、其它词
 * 相对它多少」。按总例数归一化时，一份只跑对 3/150 例的提交所有条都短得看不见，
 * 分布就读不出来了。占已结算例数的比例另外给（`share`），两个问题分开回答。
 *
 * **颜色不表达词义。** 词是题包自己起的，平台不理解 `correct` 是好是坏，所以
 * 没有「绿=对、红=错」这种映射；条一律用主色，靠长度和数字说话（风格约定 §1.4：
 * 颜色不能是唯一的信息载体）。计数为 0 的词（题包声明过但没发生）弱化：文字转灰、
 * 条走 --pico-muted-border-color，那是「有没有发生」这个状态，不是词义。
 *
 * 用原生 `<progress>` 而不是自己画 div：浏览器自带进度语义，读屏能念（§3.7）。
 */
function TagGroup({ data, settled }: {
    data: Record<string, number>;
    settled: number | null;
}) {
    const rows = tagRows(data, settled);
    if (rows.length === 0) return <p className="muted">这批还没有结果。</p>;
    return (
        <div className="div-table">
            <table className="tagdist">
                <tbody>
                    {rows.map(row => (
                        <tr key={row.tag}
                            className={row.count === 0 ? 'tagdist--none' : undefined}>
                            <th className="tagdist-word">{row.tag}</th>
                            <th className="tagdist-bar">
                                <progress value={row.count} max={Math.max(1, rows[0].count)}
                                    aria-label={`${row.tag} ${row.count}`} />
                            </th>
                            <th className="tagdist-count">
                                {row.count.toLocaleString()}
                                {row.share !== null && (
                                    <span className="tagdist-share"
                                        title={`占该批次已结算 ${settled} 例的比例`}>
                                        {`（${(row.share * 100).toFixed(0)}%）`}
                                    </span>
                                )}
                            </th>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}

/**
 * 一份工程题提交的详情：`/problem/:id/:track/submission/:sid`。
 *
 * 它**不是** versus 那个 `Submission.tsx`：那份是「一个程序打过的所有局」，
 * 这份是「一次评测的逐例结果」。两个页面像，但数据没有一处相同，共用一个
 * 组件反而要到处分支。
 *
 * 可见性（X24，`docs/api.md` §6）决定版面：
 * - **作者**看得到逐例结果（`cases`）、编译错误（`compileError`）和源码（`code`）；
 * - **其他人**只看到公开字段，`cases` 和 `code` 这两个键根本不存在。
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
                            <h4>Cases {`${cases.length} / ${submission.casesTotal}`}</h4>
                            <p>
                                {submission.status === 'evaluating' && '- Evaluating -'}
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
                    {!cases && <p> - </p>}
                    {/* 词表计数是公开的，非作者也看得到（和榜单的 casesFailed
                        同级）。两块分开画：赛中和赛后是两批不同的实例，合成
                        一个表就等于替读者做了一次没有意义的相加。 */}
                    <h4>Tags</h4>
                    <p className="muted">赛中和赛后是两批不同的实例，两块计数不可相加。</p>
                    <TagGroup data={submission.tags.contest} settled={submission.casesDone} />
                    <h4>Tags · system test</h4>
                    {/* 赛后那块**没有分母**：详情载荷只给赛中的 casesDone，
                        没有 st_casesDone。按任务约定「拿不到就只给相对条」，
                        所以这里传 null，不拿赛中的例数冒充。 */}
                    <TagGroup data={submission.tags.system} settled={null} />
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
            {/* 源码和 `cases` 同一个判定：只有作者拿得到，非作者的响应里没有这个键。
                用 React 文本节点渲染，不碰 innerHTML——源码是用户输入。 */}
            {submission.code !== undefined && (
                <div className="container">
                    <pre><code>{submission.code}</code></pre>
                </div>
            )}
        </div>
    );
}
