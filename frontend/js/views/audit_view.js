export const auditView = `
<section class="view audit" v-if="tab===9">
  <header class="view-head"><h2>操作审计</h2><p class="muted">关闸、出清、封存与结算留痕</p></header>
  <ul class="audit-feed">
    <li v-for="a in auditRows" :key="a.id">
      <time>{{ a.created_at }}</time>
      <strong>{{ a.actor }}</strong>
      <span>{{ a.action }}</span>
      <code>{{ a.target }}</code>
      <code class="audit-detail" v-if="a.detail_json && a.detail_json !== '{}'">{{ a.detail_json }}</code>
    </li>
  </ul>
  <p class="hint">「考核重算」留痕分字段记录过滤后基数 base、含作废总量 gross 与作废排除键，过滤缺失与累计虚高可分表核对。</p>
</section>`;