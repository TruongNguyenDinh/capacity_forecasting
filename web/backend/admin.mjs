import readline from 'node:readline';
import {randomBytes} from 'node:crypto';
import {PythonWorker} from './python.mjs';
import {passwordRecord} from './auth.mjs';

const ask=question=>new Promise(resolve=>{const rl=readline.createInterface({input:process.stdin,output:process.stdout});rl.question(question,value=>{rl.close();resolve(value.trim());});});
function askSecret(question) {
  if(!process.stdin.isTTY) return Promise.reject(new Error('Run this command in an interactive terminal so passwords are not echoed'));
  return new Promise((resolve,reject)=>{
    const input=process.stdin, output=process.stdout;
    output.write(question);
    let value='';
    const done=(error)=>{input.setRawMode(false);input.pause();input.removeListener('data',onData);output.write('\n');error?reject(error):resolve(value);};
    const onData=buffer=>{
      for(const char of buffer.toString('utf8')){
        if(char==='\u0003') return done(new Error('Cancelled'));
        if(char==='\r'||char==='\n') return done();
        if(char==='\u007f'||char==='\b') value=value.slice(0,-1);
        else if(char>=' ') value+=char;
      }
    };
    input.setRawMode(true);input.resume();input.on('data',onData);
  });
}

async function main() {
  if(!process.stdin.isTTY||!process.stdout.isTTY)throw new Error('Run this command in an interactive terminal');
  const worker=new PythonWorker();
  try {
    if(process.argv[2]==='create-admin') {
      const username=await ask('ADMIN username: ');
      const email=(await ask('ADMIN Gmail: ')).toLowerCase();
      if(!/^[a-zA-Z0-9_.-]{3,40}$/.test(username)||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email))throw new Error('Invalid username or email');
      const password=await askSecret('ADMIN password (min 6 characters; letters, numbers and @ only): ');
      const confirmation=await askSecret('Confirm password: ');
      if(password!==confirmation) throw new Error('Passwords do not match');
      const record=await passwordRecord(password);
      await worker.request('auth',{action:'create_admin',username,email,...record});
      console.log(`Created ADMIN account '${username}'.`);
    } else if(process.argv[2]==='reset-password') {
      const username=process.argv[3]||await ask('Account username: ');
      const user=await worker.request('auth',{action:'user_by_username',username});
      if(!user||!['ADMIN','USER'].includes(user.role))throw new Error('Account not found');
      const initialPassword=randomBytes(12).toString('hex');
      const record=await passwordRecord(initialPassword);
      await worker.request('auth',{action:'admin_reset_password',actor_id:null,user_id:user.id,...record});
      console.log(`Temporary password for ${username} (displayed once): ${initialPassword}\nThe user must change it after login.`);
    } else throw new Error('Usage: node backend/admin.mjs create-admin | reset-password [username]');
  } finally {worker.close();}
}

main().catch(error=>{console.error(error.message);process.exitCode=1;});
