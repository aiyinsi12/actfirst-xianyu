<script setup>
import { onMounted, ref } from 'vue'
import { api, post, session, clearSession, aborted, list } from './api'
import { roles } from './format'
import Workbench from './Workbench.vue'
import './style.css'
import './atelier.css'
import './rail.css'
const accounts=ref([]), username=ref(''), password=ref(''), error=ref(''), busy=ref(true)
async function accountsForDemo() {
  try {accounts.value=list(await api('/demo/accounts'))} catch {accounts.value=[]}
}
onMounted(async()=>{
  try {session.user=await api('/auth/me')} catch(e){if(aborted(e))return}
  await accountsForDemo()
  busy.value=false
})
function choose(e) {
  username.value=e.target.value
  password.value='local-demo-2026'
  error.value=''
}
async function login(){
  if(busy.value)return
  busy.value=true;error.value=''
  try {
    await post('/auth/login',{username:username.value,password:password.value})
    session.user=await api('/auth/me')
    password.value='';username.value=''
  }catch(e){if(!aborted(e))error.value=e.message}finally{busy.value=false}
}
async function logout(){
  clearSession();busy.value=true;error.value='';password.value='';username.value=''
  try{await post('/auth/logout',{})}catch(e){if(!aborted(e))error.value=e.message}
  await accountsForDemo();busy.value=false
}
</script>
<template>
  <Workbench v-if="session.user" :key="session.epoch" :user="session.user" @logout="logout"/>
  <main v-else class="signin">
    <header class="shop-sign"><i class="awning" aria-hidden="true"></i><strong>鲜域</strong><span>门店运维</span></header>
    <section class="login-form"><form @submit.prevent="login">
      <h2>账号登录</h2>
      <label v-if="accounts.length">选择演示账号<select aria-label="选择演示账号" :value="username" @change="choose"><option value="" disabled>选择角色与账号</option><option v-for="a in accounts" :key="a.username" :value="a.username">{{roles[a.role]||a.role}} · {{a.name}}（{{a.username}}）</option></select></label>
      <label>登录账号<input v-model.trim="username" autocomplete="username" required></label>
      <label>密码<input v-model="password" type="password" autocomplete="current-password" required></label>
      <p v-if="error" class="error" role="alert">{{error}}</p><button class="primary wide" :disabled="busy">{{busy?'连接中…':'进入工作台'}}</button>
    </form></section>
  </main>
</template>
