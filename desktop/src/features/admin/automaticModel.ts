import type { Model, Service } from './types'

type Source = Pick<Service, 'auto_model_profile_id' | 'auto_openrouter_model'>

export function selectedSource(item?: Source) {
  return item?.auto_model_profile_id ?? (item?.auto_openrouter_model ? 'legacy' : '')
}

export function sourceFields(selection: string, item?: Source): Source {
  return {
    auto_model_profile_id: selection && selection !== 'legacy' ? selection : null,
    auto_openrouter_model: selection === 'legacy' ? item?.auto_openrouter_model ?? null : null,
  }
}

export function availableProfiles(profiles: Model[]) {
  return profiles.filter(profile => profile.is_enabled && profile.provider_enabled)
}
