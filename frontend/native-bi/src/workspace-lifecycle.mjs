/** One ordered owner for the document-wide Perspective resources. */
export function createWorkspaceLifecycle(release) {
  let generation=0, readyGeneration=null, tail=Promise.resolve();
  function guard(expected){
    if(expected!==generation){const error=new Error('Perspective 工作区请求已被更新的操作替代');error.name='StaleWorkspaceError';throw error;}
  }
  function enqueue(fn){const task=tail.then(fn);tail=task.catch(()=>{});return task;}
  return {
    replace(operation){
      const expected=++generation,check=()=>guard(expected);readyGeneration=null;
      return enqueue(async()=>{
        check();await release();check();
        try{const result=await operation(check);check();readyGeneration=expected;return result;}
        catch(error){await release();throw error;}
      });
    },
    clear(){++generation;readyGeneration=null;return enqueue(release);},
    ready(){return readyGeneration===generation;},
    use(operation){
      const expected=generation,check=()=>guard(expected);
      if(readyGeneration!==expected){const error=new Error('Perspective 工作区正在切换或尚未加载');error.name='StaleWorkspaceError';return Promise.reject(error);}
      return enqueue(async()=>{check();const result=await operation(check);check();return result;});
    },
  };
}

/** A timed-out creation may still resolve; retire that resource, not a newer owner. */
export async function boundedResource(promise, step, label, ms, retire) {
  const pending=Promise.resolve(promise);
  try{return await step(pending,label,ms);}
  catch(error){ // Handle an already-resolved resource as well.
    pending.then(value=>retire(value),()=>{}).catch(()=>{});
    throw error;
  }
}
