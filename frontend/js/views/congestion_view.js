export const congestionView = `
<section class="view congestion" v-if="tab===3">
  <header class="view-head"><h2>阻塞锁</h2><p class="muted">断面越限处置与入账互锁</p></header>
  <table class="data-table">
    <thead><tr><th>交易日</th><th>时段</th><th>状态</th><th>锁定人</th><th>操作</th></tr></thead>
    <tbody>
      <tr v-for="row in congestionRows" :key="row.period_id">
        <td>{{ row.trade_date }}</td><td>{{ row.period_code }}</td>
        <td><span :class="row.locked ? 'pill locked' : 'pill open'">{{ row.locked ? '已锁定' : '未锁定' }}</span></td>
        <td>{{ row.locked_by || '—' }}</td>
        <td><button class="btn sm" v-if="canDispatch && !row.locked" @click="lockRow(row.period_id)">锁定</button></td>
      </tr>
    </tbody>
  </table>
  <p class="hint">正式偏差考核须先完成阻塞锁定，否则整笔拒写。</p>
  <div class="recalc-card">
    <strong>重算过滤卡位（recalc:period:*）</strong>
    <p class="muted">同一时段并发重算仅一个成功，卡位随重算事务结束释放；下表为当前 row_locks 中的重算卡位痕迹。</p>
    <table class="data-table" v-if="recalcLocks.length">
      <thead><tr><th>卡位键</th><th>持有人</th><th>获取时间</th><th>TTL(秒)</th></tr></thead>
      <tbody>
        <tr v-for="l in recalcLocks" :key="l.lock_key">
          <td><code>{{ l.lock_key }}</code></td><td>{{ l.holder }}</td><td>{{ l.acquired_at }}</td><td>{{ l.ttl_seconds }}</td>
        </tr>
      </tbody>
    </table>
    <p v-else class="muted">无在途重算卡位（提交后即释放）。</p>
  </div>
</section>`;