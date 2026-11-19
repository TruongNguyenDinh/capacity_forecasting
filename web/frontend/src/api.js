export async function api(path,options={}) {
  const response=await fetch(path,{credentials:'same-origin',...options,
    headers:{...(options.body?{'Content-Type':'application/json'}:{}),...(options.headers||{})}});
  const body=await response.json().catch(()=>({}));
  if(!response.ok) throw new Error(body.error||body.message||`HTTP ${response.status}`);
  return body;
}

export const post=(path,body={})=>api(path,{method:'POST',body:JSON.stringify(body)});
