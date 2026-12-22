import { useEffect, useId, useRef, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { X } from 'lucide-react'
import { useTranslation } from 'react-i18next'

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'solid' | 'outline' | 'ghost' | 'icon'
}

export function Button({ variant = 'solid', className = '', ...props }: ButtonProps) {
  return <button type="button" className={`button ${variant} ${className}`} {...props} />
}

export function Mark() {
  return (
    <svg aria-hidden="true" width="46" height="30" viewBox="12 32 104 64" fill="currentColor">
      <path d="M12 32h19l10 40 14-40h17l10 40 14-40h20L91 96H72L62 60 49 96H29Z" />
    </svg>
  )
}

type DialogProps = { locked?: boolean; title: string; children: ReactNode; onClose: () => void }

export function Dialog({ title, children, onClose, locked = false }: DialogProps) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()

  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); if (!locked) onClose() }}
      onClick={event => {
        if (!locked && event.target === event.currentTarget) onClose()
      }}
    >
      <div className="dialog-content">
        <div className="flex items-center justify-between gap-4">
          <h2 id={titleId}>{title}</h2>
          <Button variant="icon" disabled={locked} aria-label={t('close')} onClick={onClose}><X size={19} /></Button>
        </div>
        {children}
      </div>
    </dialog>
  )
}

type Options<T extends string> = {
  label: string
  values: readonly T[]
  value: T
  onChange: (value: T) => void
  display: (value: T) => string
}

export function Segments<T extends string>({ label, values, value, onChange, display }: Options<T>) {
  return (
    <div role="group" aria-label={label} className="segments">
      {values.map(item => (
        <button key={item} type="button" aria-pressed={value === item} onClick={() => onChange(item)}>
          {display(item)}
        </button>
      ))}
    </div>
  )
}
