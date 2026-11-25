/**
 * 上传配额的显示。
 *
 * **配额的语义**（`docs/接口变更-前端清单.md` §2.3、§3.2）：
 *
 * - 512 MiB 是「每人每赛道」的累计上传额度，AI 赛道和人类赛道各算各的。
 * - **按提交扣，永不退还。** 同一份文件传两次扣两次。
 * - `modelBytes` 是「这一条提交扣了多少」，不是模型多大。不带文件重新提交时
 *   它是 0，而模型是沿用的——这是最容易读错的一个数，所以在界面上单独解释。
 *
 * 为什么单独做成组件：提交表单（提交后显示回执）和提交详情页（显示模型规模）
 * 都要画同一根进度条。两处各写一遍，将来改阈值就要改两个地方。
 */
import { formatMiB } from './format';

/**
 * 警戒阈值。
 *
 * 80% 开始变黄、95% 变红。不是为了好看：**配额不退**，撞上 512 MiB 之后
 * 就再也传不了新模型，只能等下一次比赛。提前一截警告比撞墙后再解释有用。
 *
 * 这两个数只在这里定义一次，进度条和文字提示都读它。
 */
const WARN_RATIO = 0.8;
const DANGER_RATIO = 0.95;

function levelOf(ratio: number): 'ok' | 'warn' | 'danger' {
    if (ratio >= DANGER_RATIO) return 'danger';
    if (ratio >= WARN_RATIO) return 'warn';
    return 'ok';
}

const LEVEL_TEXT = {
    ok: '',
    warn: '余额不多了。',
    danger: '快用完了——配额不会退还，用完就传不了新模型。',
};

/**
 * 一条 `已用 / 总量` 的进度条。
 *
 * 用 `<progress>` 而不是自己画 div：PicoCSS 已经给 `progress` 定了样式
 * （高度、圆角、深色模式），浏览器还自带「无值 = 不确定状态」的语义。
 * 颜色靠覆盖 `--pico-progress-color` 这个 Pico 变量，不写死颜色值，
 * 所以深浅主题都能看。
 *
 * 两个防御性处理，都是真实会遇到的：
 * - `total <= 0` 时（老响应、或字段缺失）不画进度条，画出来会是一个
 *   永远 0% 的假条，比不显示更误导。
 * - `used > total`（理论上不该发生，但配额是累计列，手工改库就可能）时
 *   夹到 100%，并在文字里显示真实数字。
 */
export function QuotaBar({ used, total, label }: { used: number; total: number; label?: string }) {
    if (!Number.isFinite(total) || total <= 0) {
        return (
            <div className="quota quota--ok">
                <div className="quota-head">
                    <span>{label ?? '上传配额'}</span>
                    <span className="quota-number">读不到配额上限</span>
                </div>
            </div>
        );
    }
    const ratio = Math.min(1, Math.max(0, used / total));
    const level = levelOf(ratio);
    return (
        <div className={`quota quota--${level}`}>
            <div className="quota-head">
                <span>{label ?? '上传配额'}</span>
                <span className="quota-number">
                    {formatMiB(used)} / {formatMiB(total)}
                    <span className="quota-pct">（{(ratio * 100).toFixed(0)}%）</span>
                </span>
            </div>
            <progress value={used} max={total} aria-label={label ?? '上传配额'} />
            {LEVEL_TEXT[level] && <small className="quota-warn">{LEVEL_TEXT[level]}</small>}
        </div>
    );
}

/**
 * 这次提交的模型状态。
 *
 * 三种状态对应清单 §3.2 那张表，**判据是 `modelBytes` 和 `modelHash` 两个字段**：
 *
 * | modelBytes | modelHash | 含义 | 显示 |
 * |---|---|---|---|
 * | 0 | null | 没有任何模型 | 不显示这一块 |
 * | 0 | 非 null | **沿用上一次，这条没扣配额** | 「沿用上次」 |
 * | > 0 | 非 null | 这次上传了新模型，扣了配额 | 「本次上传」 |
 *
 * 中间那行是最容易做错的：`modelBytes === 0` 不等于「没有模型」。
 * 它的意思是「这条提交没为模型付钱」，而模型可能正沿用着。
 */
export function ModelState({ modelBytes, modelHash }: {
    modelBytes: number;
    modelHash: string | null;
}) {
    if (!modelHash) return null;

    const inherited = modelBytes === 0;
    return (
        <div className="model-state">
            <div className="model-state-line">
                {inherited ? (
                    <>
                        <span className="tag tag--outline tag--sm">沿用上次</span>
                        {' '}这条提交没有更换模型，<b>不扣配额</b>。
                    </>
                ) : (
                    <>
                        <span className="tag tag--primary tag--sm">本次上传</span>
                        {' '}模型 {formatMiB(modelBytes)}，<b>已扣配额</b>。
                    </>
                )}
            </div>
            <div className="model-state-line model-hash">
                模型哈希 <code>{modelHash.slice(0, 16)}…</code>
                {/* 哈希是公开的（清单 §3.3）：让人能确认「换没换模型」而看不见内容。 */}
            </div>
        </div>
    );
}

/**
 * 提交详情页上的「对手模型规模」。
 *
 * 这是公开信息（清单 §3.3）：大小能区分「60 MiB 的神经网络」和
 * 「2 KiB 的手写启发式」两种解法，哈希能确认换没换，内容永远不给。
 * 模型被清理之后这两个字段仍然可查，所以这里不写「已清理」，
 * 因为我们从这两个字段上**看不出**内容还在不在——那是服务端的事。
 */
export function ModelBadge({ modelBytes, modelHash }: {
    modelBytes: number;
    modelHash: string | null;
}) {
    if (!modelHash || modelBytes <= 0) {
        return <span className="muted">无模型</span>;
    }
    return (
        <span title={`sha256: ${modelHash}`}>
            {formatMiB(modelBytes)}
            {' '}<code className="model-hash-short">{modelHash.slice(0, 7)}</code>
        </span>
    );
}