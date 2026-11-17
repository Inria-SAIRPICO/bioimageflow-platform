import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import PrimeVue from 'primevue/config'
import { api } from '@/api/client'
import {
  applyWorkflowFormatMigrations,
  getWorkflowFormatStatus,
} from '@/api/workflowFormats'
import {
  canvasIdFromPanelId,
  canvasSessionRegistry,
} from '@/sessions/canvasSessionRegistry'
import { useUIStore } from '@/stores/ui'
import { useWorkflowStore } from '@/stores/workflow'
import { useLoggerStore } from '@/stores/logger'
import { makeGraph } from '@/test-utils/graphFixtures'
import WorkflowsPanel from '../WorkflowsPanel.vue'
import type { WorkflowInfo } from '@/api/types'

vi.mock('@/api/client', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}))

vi.mock('@/api/workflowFormats', () => ({
  getWorkflowFormatStatus: vi.fn(),
  applyWorkflowFormatMigrations: vi.fn(),
}))

const workflows: WorkflowInfo[] = [
  {
    relative_path: 'alpha_api',
    id: 'alpha_api',
    name: 'alpha_api',
    folder: '',
    display_name: 'Alpha Workflow',
    description: 'Segment nuclei and measure intensities.',
    path: '/library/workflows/alpha_api/workflow.json',
    results_path: '/library/workflows/alpha_api/results',
    last_modified: '2026-04-30T12:34:56Z',
      identity_generation: 0,
  },
  {
    relative_path: 'beta_api',
    id: 'beta_api',
    name: 'beta_api',
    folder: '',
    display_name: 'Beta Workflow',
    description: null,
    path: '/library/workflows/beta_api/workflow.json',
    results_path: '/library/workflows/beta_api/results',
    last_modified: '2026-05-01T08:00:00Z',
      identity_generation: 0,
  },
]


function cloneTree<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

function removeNode(nodes: any[], key: string): any | null {
  const index = nodes.findIndex((node) => node.key === key)
  if (index !== -1) {
    return nodes.splice(index, 1)[0]
  }
  for (const node of nodes) {
    const removed = removeNode(node.children ?? [], key)
    if (removed) return removed
  }
  return null
}

function findNode(nodes: any[], key: string): any | null {
  for (const node of nodes) {
    if (node.key === key) return node
    const child = findNode(node.children ?? [], key)
    if (child) return child
  }
  return null
}

async function dropTreeNode(wrapper: ReturnType<typeof mount>, dragKey: string, buildValue: (nodes: any[], dragNode: any) => any[]): Promise<void> {
  const vm = wrapper.vm as any
  const nodes = cloneTree(vm.treeNodes)
  const dragNode = removeNode(nodes, dragKey)
  if (!dragNode) throw new Error(`Missing drag node ${dragKey}`)
  await vm.onTreeNodeDrop({
    value: buildValue(nodes, dragNode),
    dragNode,
  } as any)
}

function mountPanel(items: WorkflowInfo[] = workflows, pinia = createPinia(), current: WorkflowInfo | null = items[0] ?? null) {
  setActivePinia(pinia)
  const store = useWorkflowStore()
  store.workflows = [...items]
  store.current = current

  return mount(WorkflowsPanel, {
    global: {
      plugins: [pinia, PrimeVue],
      stubs: {
        Button: true,
        Dialog: {
          props: ['visible'],
          template: '<div v-if="visible"><slot /><slot name="footer" /></div>',
        },
        Textarea: {
          props: ['modelValue'],
          emits: ['update:modelValue'],
          template: `<textarea v-bind="$attrs" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
        },
      },
    },
  })
}

describe('WorkflowsPanel', () => {
  beforeEach(() => {
    canvasSessionRegistry.dispose()
    setActivePinia(createPinia())
    vi.mocked(api.get).mockReset()
    vi.mocked(api.post).mockReset()
    vi.mocked(api.patch).mockReset()
    vi.mocked(api.delete).mockReset()
    vi.mocked(getWorkflowFormatStatus).mockReset()
    vi.mocked(applyWorkflowFormatMigrations).mockReset()
    vi.mocked(getWorkflowFormatStatus).mockResolvedValue({
      notices: [],
      pending_plan_id: null,
    })
  })

  it('warns when workflow files were migrated or cannot be loaded', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useWorkflowStore()
    vi.spyOn(store, 'fetchWorkflowTree').mockResolvedValue([])
    vi.mocked(getWorkflowFormatStatus).mockResolvedValueOnce(
      {
        pending_plan_id: null,
        notices: [
        {
          status: 'migrated',
          workflow_id: 'Demo/fish',
          path: '/workspace/workflows/Demo/fish/workflow.json',
          detail: 'Updated a workflow saved by an earlier platform version.',
          backup_paths: ['/workspace/workflows/Demo/fish/.bioimageflow/backups/workflow.json'],
        },
        {
          status: 'error',
          workflow_id: 'broken',
          path: '/workspace/workflows/broken/workflow.json',
          detail: 'The workflow document is invalid.',
          backup_paths: [],
        },
        ],
      },
    )
    const wrapper = mountPanel([], pinia)

    await flushPromises()

    const warning = wrapper.find('[data-testid="workflow-format-warning"]')
    expect(warning.text()).toContain('Demo/fish')
    expect(warning.text()).toContain('updated to the current format')
    expect(warning.text()).toContain('broken')
    expect(warning.text()).toContain('The workflow document is invalid.')
  })

  it('defers and later confirms a pending workflow format update', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useWorkflowStore()
    vi.spyOn(store, 'fetchWorkflowTree').mockResolvedValue([])
    vi.mocked(getWorkflowFormatStatus).mockResolvedValueOnce({
      pending_plan_id: `sha256:${'1'.repeat(64)}`,
      notices: [{
        status: 'pending',
        workflow_id: 'Old workflow',
        path: '/workspace/workflows/Old workflow/workflow.json',
        detail: 'Update required.',
        backup_paths: [],
      }],
    })
    vi.mocked(applyWorkflowFormatMigrations).mockResolvedValueOnce({
      pending_plan_id: null,
      notices: [{
        status: 'migrated',
        workflow_id: 'Old workflow',
        path: '/workspace/workflows/Old workflow/workflow.json',
        detail: 'Updated.',
        backup_paths: ['/workspace/.bioimageflow/backups/workflow-format/plan/workflow.json'],
      }],
    })
    const wrapper = mountPanel([], pinia)
    await flushPromises()

    expect(wrapper.find('[data-testid="workflow-format-dialog"]').exists()).toBe(true)
    await wrapper.get('[data-testid="workflow-format-not-now"]').trigger('click')
    expect(wrapper.find('[data-testid="workflow-format-dialog"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="workflow-format-warning"]').text()).toContain(
      'unavailable until it is updated',
    )

    await wrapper.get('[data-testid="workflow-format-review"]').trigger('click')
    await wrapper.get('[data-testid="workflow-format-update"]').trigger('click')
    await flushPromises()

    expect(applyWorkflowFormatMigrations).toHaveBeenCalledWith(`sha256:${'1'.repeat(64)}`)
    expect(store.fetchWorkflowTree).toHaveBeenLastCalledWith({ fresh: true })
    expect(wrapper.find('[data-testid="workflow-format-dialog"]').exists()).toBe(false)
    const warning = wrapper.get('[data-testid="workflow-format-warning"]').text()
    expect(warning).toContain('A backup was preserved')
    expect(warning).toContain('/workspace/.bioimageflow/backups/workflow-format/plan/workflow.json')
  })

  it('keeps a stale migration preview open with the server detail', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useWorkflowStore()
    vi.spyOn(store, 'fetchWorkflowTree').mockResolvedValue([])
    vi.mocked(getWorkflowFormatStatus).mockResolvedValueOnce({
      pending_plan_id: `sha256:${'2'.repeat(64)}`,
      notices: [{
        status: 'pending',
        workflow_id: 'Changed workflow',
        path: '/workspace/workflows/Changed workflow/workflow.json',
        detail: 'Update required.',
        backup_paths: [],
      }],
    })
    vi.mocked(applyWorkflowFormatMigrations).mockRejectedValueOnce({
      response: {
        data: {
          detail: 'Workflow files changed after the preview; review again.',
        },
      },
    })
    const wrapper = mountPanel([], pinia)
    await flushPromises()

    await wrapper.get('[data-testid="workflow-format-update"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="workflow-format-dialog"]').isVisible()).toBe(true)
    expect(wrapper.get('[data-testid="workflow-format-error"]').text()).toBe(
      'Workflow files changed after the preview; review again.',
    )
    expect(useLoggerStore().entries.slice(-1)[0]?.message).toBe(
      'Workflow update failed: Workflow files changed after the preview; review again.',
    )
  })

  it('renders compact workflow rows with display name and modified time only', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    const row = wrapper.find('[data-testid="workflow-row-alpha_api"]')
    expect(row.text()).toContain('Alpha Workflow')
    expect(row.find('[data-testid="workflow-row-time-alpha_api"]').text()).not.toBe('')
    expect(row.text()).not.toContain('alpha_api')
    expect(row.text()).not.toContain('/library/workflows/alpha_api')
    expect(row.text()).not.toContain('Segment nuclei')
  })

  it('shows selected workflow details with description, API name, and storage path', async () => {
    const wrapper = mountPanel()
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')

    expect(wrapper.emitted('select-workflow')?.[0]).toEqual(['beta_api'])
    expect(wrapper.find('[data-testid="workflow-detail-description"]').text()).toContain(
      'No description.',
    )
    expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('beta_api')
    expect(wrapper.find('[data-testid="workflow-detail-path"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="workflow-detail-storage-path"]').text()).toContain(
      'Per-node latest successful results',
    )
    const openButton = wrapper.find('[data-testid="workflow-open-btn"]')
    expect(openButton.attributes('label')).toBe('Open workflow')
    expect(openButton.attributes('icon')).toBeUndefined()
    const revealButton = wrapper.find('[data-testid="workflow-reveal-folder-btn"]')
    expect(revealButton.element.closest('dt')?.textContent).toContain('Latest outputs')
  })


  it('keeps an explicit row selection when a pending startup workflow finishes loading', async () => {
    const wrapper = mountPanel(workflows, createPinia(), null)
    const store = useWorkflowStore()
    const dispatchSpy = vi.spyOn(window, 'dispatchEvent')
    try {
      await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')
      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('beta_api')

      // The saved startup read completes after the user's newer row selection.
      store.current = workflows[0]!
      await flushPromises()
      await wrapper.find('[data-testid="workflow-open-btn"]').trigger('click')

      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('beta_api')
      expect(wrapper.emitted('open-workflow')?.[0]).toEqual(['beta_api'])
      expect(dispatchSpy).toHaveBeenCalledWith(expect.objectContaining({
        type: 'bioimageflow:workflow-command',
        detail: { action: 'open', name: 'beta_api', folderId: undefined },
      }))
    } finally {
      dispatchSpy.mockRestore()
      wrapper.unmount()
    }
  })

  it.each(['row', 'padding', 'keyboard'])('the already selected fallback %s gesture acquires Browse ownership', async (gesture) => {
    const wrapper = mountPanel(workflows, createPinia(), null)
    const store = useWorkflowStore()
    try {
      await flushPromises()
      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('alpha_api')
      if (gesture === 'keyboard') await wrapper.find('.p-tree-node').trigger('keydown', { code: 'Space', key: ' ' })
      else if (gesture === 'padding') await wrapper.find('.p-tree-node-content').trigger('click')
      else await wrapper.find('[data-testid="workflow-row-alpha_api"]').trigger('click')
      store.activateWorkflow('beta_api', undefined, 'startup')
      await flushPromises()
      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('alpha_api')
    } finally {
      wrapper.unmount()
    }
  })

  it.each(['row', 'folder'])('preserves %s Browse through a deferred public startup load and activation', async (selection) => {
    const wrapper = mountPanel(workflows, createPinia(), null)
    const store = useWorkflowStore()
    let release!: (value: unknown) => void
    vi.mocked(api.get).mockReturnValueOnce(new Promise(resolve => { release = resolve }))
    const loading = store.loadWorkflow('alpha_api', undefined, {
      rememberAsLastOpened: false, presentationCause: 'startup',
    })
    try {
      if (selection === 'row') {
        await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')
      } else {
        store.workflowFolders = [{ id: 'Analysis', name: 'Analysis', parentId: null }]
        await flushPromises()
        await wrapper.find('[data-testid="workflow-folder-Analysis"]').trigger('click')
        await wrapper.find('[data-testid="workflow-folder-Analysis"]').trigger('click')
      }
      release({ data: { info: workflows[0], graph: makeGraph() } })
      await loading
      store.activateWorkflow('alpha_api', undefined, 'startup')
      await flushPromises()
      if (selection === 'row') {
        await wrapper.find('[data-testid="workflow-open-btn"]').trigger('click')
        expect(wrapper.emitted('open-workflow')?.[0]).toEqual(['beta_api'])
      } else {
        await wrapper.find('[data-testid="workflow-new-btn"]').trigger('click')
        expect(wrapper.emitted('new-workflow')?.[0]).toEqual(['Analysis'])
      }
    } finally {
      wrapper.unmount()
    }
  })

  it.each([['foreground', 'startup'], ['startup', 'foreground']] as const)(
    'consumes %s then %s in one flush without passive metadata undoing foreground intent',
    async (first, second) => {
      const wrapper = mountPanel(workflows, createPinia(), null)
      const store = useWorkflowStore()
      try {
        for (const cause of [first, second]) store.activateWorkflow(cause === 'foreground' ? 'beta_api' : 'alpha_api', undefined, cause)
        store.activateWorkflow(store.currentName!, undefined, 'passive')
        // Same-name metadata refresh clears the pairing marker but has no name transition.
        vi.mocked(api.get).mockResolvedValueOnce({ data: { info: { ...store.current }, graph: makeGraph() } })
        await store.refreshWorkflowDependencies(store.currentName!)
        await flushPromises()
        expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('beta_api')
      } finally {
        wrapper.unmount()
      }
    },
  )

  it.each(['load', 'create'])('first deliberate %s owns selection before late startup', async (operation) => {
    const wrapper = mountPanel(workflows, createPinia(), null)
    const store = useWorkflowStore()
    try {
      await wrapper.find('[data-testid="workflow-row-alpha_api"]').trigger('click')
      if (operation === 'create') {
        vi.mocked(api.post).mockResolvedValueOnce({ data: workflows[1] })
        await store.createWorkflow({ name: 'beta_api', display_name: 'Beta Workflow' })
      } else {
        vi.mocked(api.get).mockResolvedValueOnce({ data: { info: workflows[1], graph: makeGraph() } })
        await store.loadWorkflow('beta_api', undefined, { rememberAsLastOpened: false })
      }
      store.activateWorkflow('alpha_api', undefined, 'startup')
      await flushPromises()
      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('beta_api')
    } finally {
      wrapper.unmount()
    }
  })

  it('a same-name deliberate activation retakes Browse ownership while metadata refresh preserves it', async () => {
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    try {
      await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')
      vi.mocked(api.get).mockResolvedValueOnce({ data: { info: workflows[0], graph: makeGraph() } })
      await store.refreshWorkflowDependencies('alpha_api')
      await flushPromises()
      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('beta_api')
      store.activateWorkflow('alpha_api')
      await flushPromises()
      expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('alpha_api')
    } finally {
      wrapper.unmount()
    }
  })

  it('follows passive public loads after a same-name foreground activation', async () => {
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    try {
      store.activateWorkflow('alpha_api')
      store.activateWorkflow('alpha_api')
      for (const info of [workflows[1]!, workflows[0]!]) {
        vi.mocked(api.get).mockResolvedValueOnce({ data: { info, graph: makeGraph({ name: info.id ?? info.name }) } })
        await store.loadWorkflow(info.id!, undefined, {
          rememberAsLastOpened: false,
          presentationCause: 'passive',
        })
        await flushPromises()
        expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain(info.id)
      }
    } finally {
      wrapper.unmount()
    }
  })

  it('edits the selected workflow description from the detail section', async () => {
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        ...workflows[1],
        description: 'Updated description',
      },
    })
    const wrapper = mountPanel()
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')

    await wrapper.find('[data-testid="workflow-edit-description-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-description-edit-input"]').setValue('Updated description')
    await wrapper.find('[data-testid="workflow-description-dialog-submit"]').trigger('click')
    await flushPromises()

    expect(api.patch).toHaveBeenCalledWith('/api/v1/workflows/beta_api', {
      action: 'update',
      description: 'Updated description',
    })
    expect(wrapper.find('[data-testid="workflow-detail-description"]').text()).toContain(
      'Updated description',
    )
  })

  it('opens the selected workflow folder in the system file browser', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({ data: { status: 'ok' } })
    const wrapper = mountPanel()
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')

    await wrapper.find('[data-testid="workflow-reveal-folder-btn"]').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith(
      '/api/v1/workflows/beta_api/outputs/latest/reveal',
    )
  })

  it('selects full workflow ids when duplicate leaf names live in different folders', async () => {
    const duplicateWorkflows: WorkflowInfo[] = [
      {
        relative_path: 'A/nuclei',
        id: 'A/nuclei',
        name: 'nuclei',
        folder: 'A',
        display_name: 'Nuclei A',
        description: null,
        path: '/library/workflows/A/nuclei/workflow.json',
        results_path: '/library/workflows/A/nuclei/results',
        last_modified: '2026-04-30T12:34:56Z',
      identity_generation: 0,
      },
      {
        relative_path: 'B/nuclei',
        id: 'B/nuclei',
        name: 'nuclei',
        folder: 'B',
        display_name: 'Nuclei B',
        description: null,
        path: '/library/workflows/B/nuclei/workflow.json',
        results_path: '/library/workflows/B/nuclei/results',
        last_modified: '2026-05-01T08:00:00Z',
      identity_generation: 0,
      },
    ]
    const wrapper = mountPanel(duplicateWorkflows)
    const store = useWorkflowStore()
    store.workflowFolders = [
      { id: 'A', name: 'A', parentId: null },
      { id: 'B', name: 'B', parentId: null },
    ]
    store.workflowFolderIds = {
      'A/nuclei': 'A',
      'B/nuclei': 'B',
    }
    await flushPromises()

    await wrapper.find('[data-testid="workflow-row-B_nuclei"]').trigger('click')

    expect(wrapper.emitted('select-workflow')?.[0]).toEqual(['B/nuclei'])
    expect(wrapper.find('[data-testid="workflow-detail-api-name"]').text()).toContain('B/nuclei')
  })

  it('emits toolbar workflow actions using the selected workflow when required', async () => {
    const dispatchSpy = vi.spyOn(window, 'dispatchEvent')
    const wrapper = mountPanel()
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')

    await wrapper.find('[data-testid="workflow-new-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-save-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-duplicate-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-import-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-export-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-delete-btn"]').trigger('click')

    expect(wrapper.emitted('new-workflow')).toHaveLength(1)
    expect(wrapper.emitted('save-workflow')).toHaveLength(1)
    expect(wrapper.emitted('duplicate-workflow')?.[0]).toEqual(['beta_api'])
    expect(wrapper.emitted('import-workflow')).toHaveLength(1)
    expect(wrapper.emitted('export-workflow')?.[0]).toEqual(['beta_api'])
    expect(wrapper.emitted('delete-workflow')?.[0]).toEqual(['beta_api'])
    expect(dispatchSpy).toHaveBeenCalledWith(expect.objectContaining({
      type: 'bioimageflow:workflow-command',
    }))
    dispatchSpy.mockRestore()
  })

  it('dispatches new workflow with the selected folder context', async () => {
    const dispatchSpy = vi.spyOn(window, 'dispatchEvent')
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    store.workflowFolders = [{
      id: 'Analysis Results',
      name: 'Analysis Results',
      parentId: null,
    }]
    await flushPromises()

    ;(wrapper.vm as any).onNodeSelect({
      data: {
        type: 'folder',
        id: 'Analysis Results',
        name: 'Analysis Results',
        hasChildren: false,
      },
    } as any)
    await wrapper.find('[data-testid="workflow-new-btn"]').trigger('click')

    expect(wrapper.emitted('new-workflow')?.[0]).toEqual(['Analysis Results'])
    expect(dispatchSpy).toHaveBeenCalledWith(expect.objectContaining({
      type: 'bioimageflow:workflow-command',
      detail: {
        action: 'new',
        folderId: 'Analysis Results',
      },
    }))
    dispatchSpy.mockRestore()
  })

  it('keeps workflow toolbar actions targeted at a workflow inside a folder', async () => {
    const nestedWorkflow: WorkflowInfo = {
      relative_path: 'Analysis Results/beta_api',
      id: 'Analysis Results/beta_api',
      name: 'beta_api',
      folder: 'Analysis Results',
      display_name: 'Beta Workflow',
      description: null,
      path: '/library/workflows/Analysis Results/beta_api/workflow.json',
      results_path: '/library/workflows/Analysis Results/beta_api/results',
      last_modified: '2026-05-01T08:00:00Z',
      identity_generation: 0,
    }
    const wrapper = mountPanel([nestedWorkflow])
    const store = useWorkflowStore()
    store.workflowFolders = [{
      id: 'Analysis Results',
      name: 'Analysis Results',
      parentId: null,
    }]
    store.workflowFolderIds = {
      'Analysis Results/beta_api': 'Analysis Results',
    }
    await flushPromises()

    await wrapper.find('[data-testid="workflow-row-Analysis_Results_beta_api"]').trigger('click')
    expect(wrapper.find('[data-testid="workflow-rename-selected-btn"]').attributes('disabled')).not.toBe('true')

    await wrapper.find('[data-testid="workflow-delete-btn"]').trigger('click')

    expect(wrapper.emitted('delete-workflow')?.[0]).toEqual(['Analysis Results/beta_api'])
    expect(wrapper.find('[data-testid="workflow-folder-delete-dialog"]').exists()).toBe(false)
  })

  it('opens the selected workflow on double click, Enter, and Open', async () => {
    const wrapper = mountPanel()

    await wrapper.find('[data-testid="workflow-row-alpha_api"]').trigger('dblclick')
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('keydown.enter')
    await wrapper.find('[data-testid="workflow-open-btn"]').trigger('click')

    expect(wrapper.emitted('open-workflow')).toEqual([
      ['alpha_api'],
      ['beta_api'],
      ['beta_api'],
    ])
  })

  it('sets the workflow drag MIME type from the whole workflow row', async () => {
    const wrapper = mountPanel()
    const setData = vi.fn()
    const dataTransfer = { setData, setDragImage: vi.fn() }

    expect(wrapper.find('[data-testid="workflow-drag-alpha_api"]').exists()).toBe(false)
    await wrapper.find('[data-testid="workflow-row-alpha_api"]').trigger('dragstart', {
      dataTransfer,
    })

    expect(setData).toHaveBeenCalledWith('application/bioimageflow-workflow', 'alpha_api')
  })

  it('creates, renames, and deletes the selected folder from the toolbar', async () => {
    const promptSpy = vi.spyOn(window, 'prompt')
    const confirmSpy = vi.spyOn(window, 'confirm')
    vi.mocked(api.post).mockResolvedValueOnce({
      data: {
        path: 'Analysis',
        display_name: 'Analysis',
        folders: [],
        workflows: [],
      },
    })
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        path: 'Published',
        display_name: 'Published',
        folders: [],
        workflows: [],
      },
    })
    vi.mocked(api.get)
      .mockResolvedValueOnce({
        data: {
          path: '',
          display_name: 'workspace',
          folders: [{
            path: 'Published',
            display_name: 'Published',
            folders: [],
            workflows: [],
          }],
          workflows,
        },
      })
      .mockResolvedValueOnce({
        data: {
          path: '',
          display_name: 'workspace',
          folders: [],
          workflows,
        },
      })
    vi.mocked(api.delete).mockResolvedValueOnce({ data: { deleted: true } })
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        relative_path: 'Analysis/beta_api',
        name: 'beta_api',
        id: 'beta_api',
        folder: 'Analysis',
        display_name: 'Beta Workflow',
        description: null,
        path: '/library/workflows/Analysis/beta_api/workflow.json',
        results_path: '/library/workflows/Analysis/beta_api/results',
        last_modified: '2026-05-01T08:00:00Z',
      identity_generation: 0,
      },
    })
    const wrapper = mountPanel()

    await wrapper.find('[data-testid="workflow-new-folder-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-folder-name-input"]').setValue('Analysis')
    await (wrapper.vm as any).submitFolderDialog()
    await flushPromises()
    const store = useWorkflowStore()
    const folder = store.workflowFolders[0]
    expect(folder.name).toBe('Analysis')
    expect(wrapper.find(`[data-testid="workflow-folder-${folder.id}"]`).text()).toContain(
      'Analysis',
    )
    expect(wrapper.find(`[data-testid="workflow-folder-rename-${folder.id}"]`).exists()).toBe(false)
    expect(wrapper.find(`[data-testid="workflow-folder-delete-${folder.id}"]`).exists()).toBe(false)

    await wrapper.find('[data-testid="workflow-rename-selected-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-folder-name-input"]').setValue('Published')
    await (wrapper.vm as any).submitFolderDialog()
    await flushPromises()
    expect(store.workflowFolders[0].name).toBe('Published')

    await wrapper.find('[data-testid="workflow-delete-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-folder-delete-confirm"]').trigger('click')
    await flushPromises()
    expect(promptSpy).not.toHaveBeenCalled()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(api.delete).toHaveBeenCalledWith(
      '/api/v1/workflows/folders/Published',
      { data: { policy: 'empty' } },
    )
    expect(store.workflowFolders).toEqual([])
    promptSpy.mockRestore()
    confirmSpy.mockRestore()
  })


  it('renames the selected workflow from the shared rename button', async () => {
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        relative_path: 'alpha_api',
        id: 'alpha_api',
        name: 'alpha_api',
        folder: '',
        display_name: 'Alpha renamed',
        description: 'Segment nuclei and measure intensities.',
        path: '/library/workflows/alpha_api/workflow.json',
        results_path: '/library/workflows/alpha_api/results',
        last_modified: '2026-04-30T12:34:56Z',
      identity_generation: 0,
      },
    })
    const wrapper = mountPanel()

    const editSelected = wrapper.find('[data-testid="workflow-rename-selected-btn"]')
    expect(editSelected.attributes('aria-label')).toBe('Edit selected item')
    expect(editSelected.attributes('title')).toBe('Edit selected item')
    await editSelected.trigger('click')
    const dialog = wrapper.find('[data-testid="workflow-folder-dialog"]')
    expect(dialog.attributes('header')).toBe('Edit workflow display name')
    expect(dialog.text()).toContain('Display name')
    await wrapper.find('[data-testid="workflow-folder-name-input"]').setValue('Alpha renamed')
    await (wrapper.vm as any).submitFolderDialog()
    await flushPromises()

    expect(wrapper.emitted('rename-workflow')?.[0]).toEqual(['alpha_api'])
    expect(api.patch).toHaveBeenCalledWith('/api/v1/workflows/alpha_api', {
      action: 'update',
      display_name: 'Alpha renamed',
    })
    expect(wrapper.find('[data-testid="workflow-row-alpha_api"]').text()).toContain('Alpha renamed')
  })

  it('shows and dismisses a storage-owner refusal when a folder rename is blocked', async () => {
    vi.mocked(api.patch).mockRejectedValueOnce(new Error('Workflow storage is owned by an active run'))
    const nestedWorkflow: WorkflowInfo = {
      ...workflows[0],
      id: 'Analysis/alpha_api',
      relative_path: 'Analysis/alpha_api',
      folder: 'Analysis',
    }
    const wrapper = mountPanel([nestedWorkflow])
    const store = useWorkflowStore()
    store.workflowFolders = [{ id: 'Analysis', name: 'Analysis', parentId: null }]
    store.workflowFolderIds = { 'Analysis/alpha_api': 'Analysis' }
    const canvasId = canvasIdFromPanelId('workflow:Analysis/alpha_api')
    useUIStore().setCanvasWorkflow(canvasId, 'Analysis/alpha_api', 'Alpha Workflow')
    canvasSessionRegistry.register({
      kind: 'root',
      canvasId,
      workflowId: 'Analysis/alpha_api',
    })
    await flushPromises()

    ;(wrapper.vm as any).selectFolder('Analysis')
    await wrapper.find('[data-testid="workflow-rename-selected-btn"]').trigger('click')
    await wrapper.find('[data-testid="workflow-folder-name-input"]').setValue('Published')
    await (wrapper.vm as any).submitFolderDialog()
    await flushPromises()

    const error = wrapper.find('[data-testid="workflow-action-error"]')
    expect(error.attributes('role')).toBe('alert')
    expect(error.text()).toMatch(/storage.*active run/is)
    expect(api.patch).toHaveBeenCalledOnce()

    await wrapper.find('[data-testid="workflow-action-error-dismiss"]').trigger('click')
    expect(wrapper.find('[data-testid="workflow-action-error"]').exists()).toBe(false)
  })

  it('clears a blocked workflow move error when the next panel action succeeds', async () => {
    vi.mocked(api.patch).mockRejectedValueOnce(new Error('Workflow storage is owned by an active run'))
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    store.workflowFolders = [{ id: 'Analysis', name: 'Analysis', parentId: null }]
    store.workflowFolderIds = { alpha_api: null, beta_api: null }
    const canvasId = canvasIdFromPanelId('workflow:alpha_api')
    useUIStore().setCanvasWorkflow(canvasId, 'alpha_api', 'Alpha Workflow')
    canvasSessionRegistry.register({ kind: 'root', canvasId, workflowId: 'alpha_api' })
    await flushPromises()

    await dropTreeNode(wrapper, 'workflow-tree-workflow_alpha_api', (nodes, dragNode) => {
      const targetFolder = findNode(nodes, 'workflow-tree-folder_Analysis')
      targetFolder.children = [...(targetFolder.children ?? []), dragNode]
      return nodes
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="workflow-action-error"]').text()).toMatch(
      /storage.*active run/is,
    )
    expect(api.patch).toHaveBeenCalledOnce()

    vi.mocked(api.post).mockResolvedValueOnce({ data: { revealed: true } })
    await (wrapper.vm as any).revealSelectedWorkflowFolder()
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith(
      '/api/v1/workflows/alpha_api/outputs/latest/reveal',
    )
    expect(wrapper.find('[data-testid="workflow-action-error"]').exists()).toBe(false)
  })

  it('offers delete-all and move-up policies when deleting a folder with children', async () => {
    vi.mocked(api.post).mockResolvedValueOnce({
      data: {
        path: 'Analysis',
        display_name: 'Analysis',
        folders: [],
        workflows: [],
      },
    })
    vi.mocked(api.delete).mockResolvedValueOnce({ data: { deleted: true } })
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        relative_path: 'Analysis/beta_api',
        name: 'beta_api',
        id: 'beta_api',
        folder: 'Analysis',
        display_name: 'Beta Workflow',
        description: null,
        path: '/library/workflows/Analysis/beta_api/workflow.json',
        results_path: '/library/workflows/Analysis/beta_api/results',
        last_modified: '2026-05-01T08:00:00Z',
      identity_generation: 0,
      },
    })
    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        path: '',
        display_name: 'workspace',
        folders: [],
        workflows,
      },
    })
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    const folder = await store.createWorkflowFolder('Analysis')
    await store.moveWorkflowToFolder('beta_api', folder.id)
    await flushPromises()

    ;(wrapper.vm as any).selectFolder(folder.id)
    await flushPromises()

    await wrapper.find('[data-testid="workflow-delete-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="workflow-folder-delete-move-up"]').exists()).toBe(true)

    await wrapper.find('[data-testid="workflow-folder-delete-move-up"]').trigger('click')
    await flushPromises()

    expect(api.delete).toHaveBeenCalledWith(
      '/api/v1/workflows/folders/Analysis',
      { data: { policy: 'move_children_up' } },
    )
  })

  it('moves a dragged workflow into a folder and keeps flattened selection behavior', async () => {
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    vi.mocked(api.post).mockResolvedValueOnce({
      data: {
        path: 'Analysis',
        display_name: 'Analysis',
        folders: [],
        workflows: [],
      },
    })
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        relative_path: 'Analysis/beta_api',
        name: 'beta_api',
        id: 'beta_api',
        folder: 'Analysis',
        display_name: 'Beta Workflow',
        description: null,
        path: '/library/workflows/Analysis/beta_api/workflow.json',
        results_path: '/library/workflows/Analysis/beta_api/results',
        last_modified: '2026-05-01T08:00:00Z',
      identity_generation: 0,
      },
    })
    const folder = await store.createWorkflowFolder('Analysis')
    await flushPromises()

    await dropTreeNode(wrapper, 'workflow-tree-workflow_beta_api', (nodes, dragNode) => {
      const targetFolder = findNode(nodes, 'workflow-tree-folder_Analysis')
      targetFolder.children = [...(targetFolder.children ?? []), dragNode]
      return nodes
    })
    await flushPromises()

    expect(store.workflowFolderIds.beta_api).toBe(folder.id)
    expect(store.flattenedWorkflows.map((workflow) => workflow.name)).toEqual([
      'alpha_api',
      'beta_api',
    ])
    await wrapper.find('[data-testid="workflow-row-beta_api"]').trigger('click')
    const emitted = wrapper.emitted('select-workflow') ?? []
    expect(emitted[emitted.length - 1]).toEqual(['beta_api'])
  })

  it('moves a dragged folder into another folder', async () => {
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    store.workflowFolders = [
      { id: 'A', name: 'A', parentId: null },
      { id: 'B', name: 'B', parentId: null },
    ]
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        path: 'B/A',
        display_name: 'A',
        folders: [],
        workflows: [],
      },
    })
    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        path: '',
        display_name: 'workspace',
        folders: [{
          path: 'B',
          display_name: 'B',
          folders: [{
            path: 'B/A',
            display_name: 'A',
            folders: [],
            workflows: [],
          }],
          workflows: [],
        }],
        workflows,
      },
    })
    await flushPromises()

    await dropTreeNode(wrapper, 'workflow-tree-folder_A', (nodes, dragNode) => {
      const targetFolder = findNode(nodes, 'workflow-tree-folder_B')
      targetFolder.children = [...(targetFolder.children ?? []), dragNode]
      return nodes
    })
    await flushPromises()

    expect(api.patch).toHaveBeenCalledWith(
      '/api/v1/workflows/folders/A',
      { new_path: 'B/A' },
    )
    expect(store.workflowFolders).toContainEqual({ id: 'B/A', name: 'A', parentId: 'B' })
  })

  it('keeps folder selection current after moving a selected folder', async () => {
    const wrapper = mountPanel()
    const store = useWorkflowStore()
    store.workflowFolders = [
      { id: 'A', name: 'A', parentId: null },
      { id: 'B Folder', name: 'B Folder', parentId: null },
    ]
    vi.mocked(api.patch).mockResolvedValueOnce({
      data: {
        path: 'B Folder/A',
        display_name: 'A',
        folders: [],
        workflows: [],
      },
    })
    vi.mocked(api.get).mockResolvedValueOnce({
      data: {
        path: '',
        display_name: 'workspace',
        folders: [{
          path: 'B Folder',
          display_name: 'B Folder',
          folders: [{
            path: 'B Folder/A',
            display_name: 'A',
            folders: [],
            workflows: [],
          }],
          workflows: [],
        }],
        workflows,
      },
    })
    await flushPromises()

    ;(wrapper.vm as any).selectFolder('A')
    await dropTreeNode(wrapper, 'workflow-tree-folder_A', (nodes, dragNode) => {
      const targetFolder = findNode(nodes, 'workflow-tree-folder_B_Folder')
      targetFolder.children = [...(targetFolder.children ?? []), dragNode]
      return nodes
    })
    await flushPromises()
    await wrapper.find('[data-testid="workflow-new-btn"]').trigger('click')

    expect(api.patch).toHaveBeenCalledWith(
      '/api/v1/workflows/folders/A',
      { new_path: 'B Folder/A' },
    )
    const newWorkflowEvents = wrapper.emitted('new-workflow') ?? []
    expect(newWorkflowEvents[newWorkflowEvents.length - 1]).toEqual(['B Folder/A'])
  })

  it('keeps items alphabetically sorted within a folder after dropping onto another row', async () => {
    const wrapper = mountPanel()
    const store = useWorkflowStore()

    await dropTreeNode(wrapper, 'workflow-tree-workflow_beta_api', (nodes, dragNode) => [
      dragNode,
      ...nodes,
    ])

    expect(store.flattenedWorkflows.map((workflow) => workflow.name)).toEqual([
      'alpha_api',
      'beta_api',
    ])
  })
})
