import { Input } from '../../components/ui/input'
import { useT } from '../../lib/i18n'

export type BudgetFieldValues = {
  tokens: string
  modelCalls: string
  toolCalls: string
  wall: string
}

export const EMPTY_BUDGET_FIELDS: BudgetFieldValues = {
  tokens: '',
  modelCalls: '',
  toolCalls: '',
  wall: '',
}

/** 仅提交 > 0 的有效字段；全空时返回 {}（调用方据此省略 budget 字段）。 */
export function budgetPayload(values: BudgetFieldValues): Record<string, number> {
  const budget: Record<string, number> = {}
  const entries: Array<[string, string]> = [
    ['max_tokens', values.tokens],
    ['max_model_calls', values.modelCalls],
    ['max_tool_calls', values.toolCalls],
    ['max_wall_seconds', values.wall],
  ]
  for (const [key, value] of entries) {
    const parsed = Number(value.trim())
    if (value.trim() && Number.isFinite(parsed) && parsed > 0) budget[key] = parsed
  }
  return budget
}

/** 协作 / 群组共享的四类任务预算硬上限输入（F-01）。 */
export function BudgetFields({
  values,
  onChange,
  disabled,
}: {
  values: BudgetFieldValues
  onChange: (next: BudgetFieldValues) => void
  disabled?: boolean
}) {
  const t = useT()
  const set = (key: keyof BudgetFieldValues, value: string) =>
    onChange({ ...values, [key]: value })
  const fields: Array<[keyof BudgetFieldValues, string]> = [
    ['tokens', t('topology.dialog.budgetTokens')],
    ['modelCalls', t('topology.dialog.budgetModelCalls')],
    ['toolCalls', t('topology.dialog.budgetToolCalls')],
    ['wall', t('topology.dialog.budgetWall')],
  ]
  return (
    <div className="grid gap-3 sm:grid-cols-2" data-budget-fields>
      {fields.map(([key, label]) => (
        <label key={key} className="flex flex-col gap-1.5">
          <span className="text-[11px] font-medium text-fg-muted">{label}</span>
          <Input
            inputMode="decimal"
            placeholder="—"
            value={values[key]}
            disabled={disabled}
            onChange={(event) => set(key, event.target.value)}
            aria-label={label}
          />
        </label>
      ))}
    </div>
  )
}