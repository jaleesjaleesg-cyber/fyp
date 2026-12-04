/** Keep a retry key only for the same immutable request payload. */
import type {AttachmentHint} from './generated/contracts';
export type Attempt={idempotency_key:string;conversation_id:string|null;content:string;attachments?:AttachmentHint[]};
function sameAttachments(left?:AttachmentHint[],right?:AttachmentHint[]):boolean {
  const a=left??[],b=right??[];
  return a.length===b.length && a.every((item,i)=>
    item.kind===b[i].kind && item.name===b[i].name && item.media_type===b[i].media_type && (item.byte_size??null)===(b[i].byte_size??null));
}
export function prepareAttempt(previous:Attempt|null,conversation:string|null,content:string,key:()=>string,attachments?:AttachmentHint[]):Attempt {
  const normalized=attachments?.length?attachments:undefined;
  return previous?.conversation_id===conversation && previous.content===content && sameAttachments(previous.attachments,normalized)
    ? previous : {idempotency_key:key(),conversation_id:conversation,content,...(normalized?{attachments:normalized}:{})};
}
export function draftAfterAcknowledgement(current:string,submitted:string):string {
  return current===submitted?'':current;
}
