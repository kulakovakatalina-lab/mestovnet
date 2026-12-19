"""Execute actual Worker editor handlers, with isolated KV and mocked HTTP only."""
from pathlib import Path
import shutil
import subprocess
import pytest


def test_private_editor_links_queue_drafts_and_verified_result(tmp_path):
    node=shutil.which('node')
    if not node:pytest.skip('Node required')
    worker=(Path(__file__).resolve().parents[1]/'bot-cloudflare/worker.js').read_text()
    script=worker.replace('export default {','const worker = {')+r'''
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
if (!globalThis.crypto) globalThis.crypto=webcrypto;
const store=new Map(),calls=[];
let event={id:'12345678',artist:'Квартет',date:'2027-01-05',time:'19:00',venue:'Клуб',source_city:'Севастополь',price:'500 ₽',description:'Джаз',source_url:'https://t.me/artist/1'};
const queue=[{...event,revision:'1111111111111111',fingerprint:'original',reasons:['проверить']}];
const env={ADMIN_ID:'44',GITHUB_MODERATION_TOKEN:'fake',MODERATION_SYNC_TOKEN:'sync',KV:{
 get:async (k,o)=>store.has(k)?(o?.type==='json'?JSON.parse(store.get(k)):store.get(k)):null,
 put:async(k,v)=>store.set(k,v),delete:async k=>store.delete(k),list:async()=>({keys:[],list_complete:true})}};
globalThis.fetch=async (url,options={})=>{
 if(url===EVENTS_URL)return Response.json([event]);
 if(url===MODERATION_URL)return Response.json(queue);
 if(url===SITE+'/event/87654321')return new Response('<link rel="canonical" href="https://mestov.net/event/12345678">');
 if(url.startsWith('https://api.telegram.org/')){calls.push(JSON.parse(options.body));return Response.json({ok:true});}
 if(url.includes('/dispatches'))return new Response(null,{status:204});
 throw new Error('Unexpected request '+url);
};
const message=(text,id=44,type='private')=>processUpdate(env,{message:{text,from:{id},chat:{id,type}}});
const click=(data,id=44,type='private')=>onCallback(env,{id:'cb',data,from:{id},message:{chat:{id,type},message_id:1}});
const draft=()=>JSON.parse(store.get(editKey(44)));
for(const bad of ['https://evil.test/event/12345678','https://mestov.net.evil.test/event/12345678','http://mestov.net/event/12345678'])assert.equal(eventLinkId(bad),undefined);
await message(SITE+'/event/12345678',45);assert.equal(store.has(editKey(45)),false);
await message(SITE+'/event/12345678',44,'group');assert.equal(store.has(editKey(44)),false);
await message(SITE+'/event/87654321');assert.equal(draft().id,event.id);
await click(`edit:${draft().token}:price`);await message('Бесплатно');
await click(`edit:${draft().token}:title`);await message('Зимний джаз');
await click(`edit:${draft().token}:source_url`);await message('https://t.me/artist/2');
assert.equal(draft().changes.source_url,'https://t.me/artist/2');
assert.equal(editError('source_url',null),'Это поле обязательно.');
assert.equal(editError('source_url','javascript:alert(1)'), 'Укажите полную ссылку https:// на источник.');
assert.equal(Object.hasOwn(EDIT_FIELDS,'ticket_url'),false);
assert.equal(draft().changes.price,'Бесплатно');assert.equal(draft().changes.title,'Зимний джаз');
assert.equal(draft().before.artist,'Квартет');
const stale=draft().token;await click(`edit:${stale}:back`);await click(`edit:${stale}:save`);
assert.equal(store.has('moderation:'+event.id),false);
await click(`edit:${draft().token}:save`);
const saved=JSON.parse(store.get('moderation:'+event.id));assert.equal(saved.edit.changes.title,'Зимний джаз');
assert.equal(saved.source_url,event.source_url);
assert.equal(saved.edit.changes.source_url,'https://t.me/artist/2');
assert.ok(calls.some(c=>c.text?.includes('Жду проверки сайта')));
assert.ok(!calls.some(c=>c.text?.includes('опубликованы и проверены')));
const result={event_id:event.id,operation_id:saved.edit.operation_id,status:'published',deployment_sha:'a'.repeat(40),revision:await editRevision({...saved.edit.before,...saved.edit.changes})};
let response=await worker.fetch(new Request('https://worker.test/moderation/edit-result',{method:'POST',body:JSON.stringify(result)}),env,{});assert.equal(response.status,403);
response=await worker.fetch(new Request('https://worker.test/moderation/edit-result',{method:'POST',headers:{Authorization:'Bearer sync'},body:JSON.stringify(result)}),env,{});assert.equal(response.status,200);
assert.ok(calls.some(c=>c.text?.includes('опубликованы и проверены')));
await click('edit:open:12345678:1111111111111111');assert.ok(draft());
await click(`edit:${draft().token}:cancel`);assert.equal(store.has(editKey(44)),false);
assert.equal(event.price,'500 ₽');
await message(SITE+'/event/12345678');
await click(`edit:${draft().token}:price`);await message('900 ₽');
event={...event,time:'20:00'};
await click(`edit:${draft().token}:save`);
assert.equal(JSON.parse(store.get('moderation:'+event.id)).edit.operation_id,saved.edit.operation_id);
assert.ok(calls.some(c=>c.text?.includes('Карточка или решение изменились')));
await click(`edit:${draft().token}:cancel`);
await click('edit:open:12345678:1111111111111111',45);
assert.equal(store.has(editKey(45)),false);

'''
    path=tmp_path/'editor.mjs';path.write_text(script)
    subprocess.run([node,str(path)],check=True)


def test_failed_publication_can_be_confirmed_later_without_duplicate_notifications(tmp_path):
    node=shutil.which('node')
    if not node:pytest.skip('Node required')
    worker=(Path(__file__).resolve().parents[1]/'bot-cloudflare/worker.js').read_text()
    script=worker.replace('export default {','const worker = {')+r'''
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
if(!globalThis.crypto)globalThis.crypto=webcrypto;
const values=new Map(),notifications=[];
const env={ADMIN_ID:'44',MODERATION_SYNC_TOKEN:'test',KV:{
 get:async(k,o)=>values.has(k)?(o?.type==='json'?JSON.parse(values.get(k)):values.get(k)):null,
 put:async(k,v)=>values.set(k,v)}};
const event_id='12345678',operation_id='11111111-1111-4111-8111-111111111111';
const after={artist:'Квартет',date:'2027-01-05',description:'Джаз',price:null,source_city:'Севастополь',source_url:'https://t.me/artist/2',time:'19:00',title:null,venue:'Клуб'};
values.set('edit-audit:'+operation_id,JSON.stringify({event_id,after}));
globalThis.fetch=async (url,options)=>{assert.ok(url.startsWith('https://api.telegram.org/'));notifications.push(JSON.parse(options.body));return Response.json({ok:true});};
const request=(result,auth='test')=>new Request('https://worker.test/moderation/edit-result',{method:'POST',headers:{Authorization:'Bearer '+auth},body:JSON.stringify(result)});
const failed={event_id,operation_id,status:'rejected',reason:'Deploy failed'};
const published={event_id,operation_id,status:'published',deployment_sha:'a'.repeat(40),revision:await editRevision(after)};
const saved=()=>JSON.parse(values.get(resultKey(operation_id)));
assert.equal((await editResult(request(failed),env)).status,200);
assert.equal(notifications.length,1);assert.equal(saved().status,'rejected');
assert.equal((await editResult(request(failed),env)).status,200);
assert.equal((await editResult(request({...failed,reason:'Another failure'}),env)).status,200);
assert.equal(notifications.length,1);
assert.equal((await editResult(request(published,'wrong'),env)).status,403);
assert.equal((await editResult(request({...published,event_id:'87654321'}),env)).status,409);
assert.equal((await editResult(request({...published,operation_id:'22222222-2222-4222-8222-222222222222'}),env)).status,409);
assert.equal((await editResult(request({...published,deployment_sha:'not-a-sha'}),env)).status,409);
assert.equal((await editResult(request({...published,revision:'b'.repeat(64)}),env)).status,409);
assert.equal(notifications.length,1);assert.equal(saved().status,'rejected');
assert.equal((await editResult(request(published),env)).status,200);
assert.equal(notifications.length,2);assert.equal(saved().status,'published');
assert.ok(notifications[1].text.includes('Изменения опубликованы и проверены'));
assert.equal((await editResult(request(published),env)).status,200);
assert.equal((await editResult(request(failed),env)).status,200);
assert.equal(notifications.length,2);assert.equal(saved().status,'published');
'''
    path=tmp_path/'callback-retry.mjs';path.write_text(script)
    subprocess.run([node,str(path)],check=True)


def test_crlf_description_validation_and_revision_match_python_without_normalization(tmp_path):
    import json
    from event_edits import revision
    from tests.test_event_edits import event
    node=shutil.which('node')
    if not node:pytest.skip('Node required')
    row=event();row['description']='Первая строка\r\nВторая строка\nТретья 🎷\r\n'
    original_description=row['description'];expected_revision=revision(row)
    worker=(Path(__file__).resolve().parents[1]/'bot-cloudflare/worker.js').read_text()
    script=worker.replace('export default {','const worker = {')+r'''
import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
if(!globalThis.crypto)globalThis.crypto=webcrypto;
'''+f'const row={json.dumps(row,ensure_ascii=False)};\nconst expected={json.dumps(expected_revision)};\n'+r'''
const before=row.description;
assert.equal(editError('description',row.description),null);
assert.equal(editError('description','Строка\nДругая'),null);
assert.equal(editError('description','Строка\r\nДругая'),null);
for(const control of ['\r','\t','\x00','\x0b','\x0c','\x1f','\x7f'])assert.ok(editError('description','До'+control+'После'));
assert.ok(editError('artist','Квартет\r\nДругое'));
assert.equal(row.description,before);
assert.equal(editSnapshot(row).description,before);
assert.equal(await editRevision(row),expected);
assert.notEqual(await editRevision({...row,description:before.replace(/\r\n/g,'\n')}),expected);
'''
    path=tmp_path/'crlf-description.mjs';path.write_text(script)
    subprocess.run([node,str(path)],check=True)
    assert row['description']==original_description and revision(row)==expected_revision
