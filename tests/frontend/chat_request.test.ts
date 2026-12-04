import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {prepareAttempt,draftAfterAcknowledgement} from '../../apps/desktop/src/chat_request.ts';
test('a lost acknowledgement can be retried without creating another command',()=>{
  const original=prepareAttempt(null,'conversation-a','hello',()=> 'key-one');
  assert.equal(prepareAttempt(original,'conversation-a','hello',()=>{throw Error('Must reuse original key')}),original);
});
test('editing a failed message or selecting a different conversation creates a new command',()=>{
  const original=prepareAttempt(null,'conversation-a','hello',()=> 'key-one');
  assert.equal(prepareAttempt(original,'conversation-a','edited',()=> 'key-two').idempotency_key,'key-two');
  assert.equal(prepareAttempt(original,null,'hello',()=> 'key-three').idempotency_key,'key-three');
});
test('text typed while a request is pending survives its acknowledgement',()=>{
  assert.equal(draftAfterAcknowledgement('next message','submitted message'),'next message');
  assert.equal(draftAfterAcknowledgement('submitted message','submitted message'),'');
});
test('staged AttachmentHint entries participate in idempotency key reuse and invalidation',()=>{
  const receipt={kind:'image' as const,name:'receipt.png',media_type:'image/png',byte_size:128};
  const first=prepareAttempt(null,'conversation-a','Inspect receipt',()=> 'key-att-1',[receipt]);
  assert.deepEqual(first.attachments,[receipt]);
  assert.equal(prepareAttempt(first,'conversation-a','Inspect receipt',()=>{throw Error('Must reuse key when attachment matches')},[{...receipt}]),first);
  assert.equal(prepareAttempt(first,'conversation-a','Inspect receipt',()=> 'key-att-2',[]).idempotency_key,'key-att-2');
  assert.equal(prepareAttempt(first,'conversation-a','Inspect receipt',()=> 'key-att-3',[{...receipt,name:'other.png'}]).idempotency_key,'key-att-3');
});
