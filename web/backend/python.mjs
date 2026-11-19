import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('../../', import.meta.url));

export class PythonWorker {
  constructor() {
    this.pending = new Map();
    this.sequence = 0;
    this.child = null;
    this.closed = false;
  }
  launch() {
    if (this.closed) throw new Error('Worker is stopped');
    if (this.child) return;
    const executable = process.env.PYTHON_BIN || path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
    const child = spawn(executable, ['-u', '-m', 'webapp.service.worker'], {
      cwd: root, stdio: ['pipe','pipe','inherit'],
      env: {...process.env, PYTHONUNBUFFERED:'1'},
    });
    this.child = child;
    const fail = (error) => {
      if (this.child !== child) return;
      this.child = null;
      for (const item of this.pending.values()) {clearTimeout(item.timer); item.reject(error);}
      this.pending.clear();
      child.kill('SIGKILL');
    };
    child.on('error', fail);
    child.on('exit', (code) => fail(new Error(`Python worker stopped (${code}); retrying shortly`)));
    child.stdin.on('error', fail);
    const lines = createInterface({input: child.stdout});
    lines.on('line', (line) => {
      let response;
      try {response = JSON.parse(line);} catch {console.error('[python]',line); return;}
      const item = this.pending.get(response.id);
      if (!item) return;
      this.pending.delete(response.id);
      clearTimeout(item.timer);
      if (response.error) item.reject(new Error(response.error));
      else item.resolve(response.result);
    });
  }
  request(method, params = {}, timeout = 60000) {
    if (this.pending.size >= 64) return Promise.reject(new Error('Service is busy; please retry'));
    try {this.launch();} catch (error) {return Promise.reject(error);}
    const id = ++this.sequence;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Python ${method} timed out; restarting worker`));
        this.child?.kill('SIGKILL');
      }, timeout);
      this.pending.set(id, {resolve,reject,timer});
      this.child.stdin.write(`${JSON.stringify({id,method,params})}\n`);
    });
  }
  close() {
    this.closed = true;
    this.child?.kill('SIGTERM');
  }
}
