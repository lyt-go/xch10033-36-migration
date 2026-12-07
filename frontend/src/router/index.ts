import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import SoilPollutionDashboard from '@/views/SoilPollutionDashboard.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'
import MigrationLinkView from '@/views/MigrationLinkView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/dashboard', name: 'dashboard', component: SoilPollutionDashboard },
    { path: '/migration', name: 'migration-link', component: MigrationLinkView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
