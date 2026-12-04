import React from 'react';
import {parse, safeLinkDisplay} from './markdown';
import type {Inline} from './markdown';

function Inlines({items}: {items: Inline[]}) {
  return <>{items.map((item, index) => {
    switch (item.type) {
      case 'code': return <code key={index}>{item.text}</code>;
      case 'strong': return <strong key={index}>{item.text}</strong>;
      case 'em': return <em key={index}>{item.text}</em>;
      // Shown, never followed: a reply cannot open pages or run actions, and dangerous schemes are redacted.
      case 'link': return <span key={index} className="md-link">{item.text} <span className="muted">({safeLinkDisplay(item.url)})</span></span>;
      default: return <React.Fragment key={index}>{item.text}</React.Fragment>;
    }
  })}</>;
}

function Lines({lines}: {lines: Inline[][]}) {
  return <>{lines.map((line, index) => <React.Fragment key={index}>{index ? <br/> : null}<Inlines items={line}/></React.Fragment>)}</>;
}

export function Markdown({text}: {text: string}) {
  return <div className="markdown">{parse(text).map((block, index) => {
    switch (block.type) {
      case 'heading': {const Tag = (`h${Math.min(6, block.level + 2)}`) as 'h3'; return <Tag key={index}><Inlines items={block.inlines}/></Tag>;}
      case 'list': return block.ordered
        ? <ol key={index} start={block.start}>{block.items.map((item, n) => <li key={n}><Inlines items={item}/></li>)}</ol>
        : <ul key={index}>{block.items.map((item, n) => <li key={n}><Inlines items={item}/></li>)}</ul>;
      case 'quote': return <blockquote key={index}><Lines lines={block.lines}/></blockquote>;
      case 'code': return <pre key={index} className="md-code" data-lang={block.lang || undefined}><code>{block.text}</code></pre>;
      case 'rule': return <hr key={index}/>;
      default: return <p key={index}><Lines lines={block.lines}/></p>;
    }
  })}</div>;
}
