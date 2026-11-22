import type { ComponentProps } from "react";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import rehypeHighlight from "rehype-highlight";
import Markdown from "react-markdown";

type Options = ComponentProps<typeof Markdown>;

const remarkPlugins: Options['remarkPlugins'] = [remarkGfm, remarkMath];
const rehypePlugins: Options['rehypePlugins'] = [
    [rehypeKatex, { strict: 'warn', macros: { '\\RR': '\\mathbb{R}' } }],
    rehypeHighlight,
];

export default function MarkdownView({ content }: { content: string }) {
    return (
        <article className='markdown-body'>
            <Markdown remarkPlugins={remarkPlugins} rehypePlugins={rehypePlugins}>
                {content}
            </Markdown>
        </article>
    );
}