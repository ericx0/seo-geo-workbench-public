import assert from "node:assert/strict";
import {test} from "node:test";
import {agentFetch} from "../local-agent/agent.mjs";
test("接口和更新只使用配置来源，禁止跟随重定向",async t=>{
  const base="http://127.0.0.1:3000";
  const mock=t.mock.method(globalThis,"fetch",async()=>({ok:true}));
  for(const rel of ["/api/agent/checkin","/api/agent/update"]){
    await agentFetch(base,rel,{redirect:"follow"});
    const [url,opts]=mock.mock.calls.at(-1).arguments;
    assert.equal(url.origin,base);
    assert.equal(opts.redirect,"error");
  }
  for(const host of ["http://example.org","https://example.org/?x","https://example.org/path"])
    assert.throws(()=>agentFetch(host,"/api/agent/checkin",{}));
  for(const path of ["https://example.org/update","//example.org/logs","http://127.0.0.1:3001/api"])
    assert.throws(()=>agentFetch(base,path,{}));
  assert.equal(mock.mock.callCount(),2);
});