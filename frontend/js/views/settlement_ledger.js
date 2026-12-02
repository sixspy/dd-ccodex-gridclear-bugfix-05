export const settlementLedgerView = `
<section class="view settlement-ledger" v-if="tab===2">
  <header class="view-head"><h2>结算流水</h2><p class="muted">草案、升正与正式入账</p></header>
  <div class="toolbar">
    <select v-model.number="selectedPeriod"><option v-for="p in periods" :key="p.id" :value="p.id">{{p.period_code}}</option></select>
    <button class="btn accent" v-if="canDispatch" @click="doPostFormal">正式结算回写</button>
    <button class="btn" v-if="canDispatch" @click="doPromote">草案升正</button>
  </div>
  <div class="ledger-summary">
    <span>正式条数 {{ formalCount }}</span>
    <span>草案条数 {{ draftCount }}</span>
    <span>有效累计电量 {{ totalEnergy }} MWh</span>
    <span>作废条数 {{ voidedCount }}</span>
    <span>作废电量 {{ voidedEnergy }} MWh</span>
  </div>
  <table class="data-table stripe">
    <thead><tr><th>时段</th><th>机组</th><th>电量</th><th>电价</th><th>金额</th><th>性质</th><th>作废</th></tr></thead>
    <tbody>
      <tr v-for="row in filteredLedger" :key="row.id" :class="row.entry_kind + (row.voided ? ' voided' : '')">
        <td>{{ row.period_code }}</td><td>{{ row.unit_code }}</td>
        <td class="num">{{ row.energy_mwh }}</td><td class="num">{{ row.price_yuan_mwh }}</td>
        <td class="num">{{ row.amount_yuan }}</td><td><span class="pill">{{ row.entry_kind }}</span></td>
        <td>
          <span v-if="row.voided" class="pill void" :title="row.void_reason">已作废</span>
          <button v-else-if="canDispatch && row.entry_kind==='formal'" class="btn sm warn"
                  @click="voidEntry(row.id)">作废</button>
          <span v-else>—</span>
        </td>
      </tr>
    </tbody>
  </table>
  <p class="hint">作废为标记不删除；偏差考核重算只认未作废正式结算，过滤条件在服务端重算提交内生效。</p>
</section>`;