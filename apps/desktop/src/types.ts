export interface MissionStep {
  id: string;
  step_order: number;
  title: string;
  description: string;
  status: string;
  assigned_role: string;
  action_type: string;
  risk_tier: number;
  requires_approval: boolean;
}

export interface Mission {
  id: string;
  title: string;
  objective: string;
  status: string;
  mission_type: "general" | "desktop" | "browser" | "build";
  workspace_path?: string | null;
  selected_coding_agent?: string | null;
  build_supervisor_state?: string | null;
  correction_iteration: number;
  max_correction_iterations: number;
  steps: MissionStep[];
}

export interface ApprovalRequest {
  id: string;
  mission_id: string;
  action_summary: string;
  target_summary: string;
  consequence_summary: string;
  action_payload?: Record<string, any>;
  reversible: boolean;
  risk_tier: number;
  status: string;
  channel?: string;
  expires_at?: string | null;
}

export interface Contact {
  id: string;
  name: string;
  email?: string | null;
  phone?: string | null;
  relationship?: string;
  aliases: string[];
}

export interface UndoEntry {
  id: string;
  operation_type: string;
  description: string;
  source_path?: string | null;
  dest_path?: string | null;
  undone: boolean;
  created_at?: string;
}

export interface SkillManifest {
  id: string;
  name: string;
  version: string;
  description: string;
  permissions: string[];
  risk_tier: number;
  tools: Array<{ name: string; description: string }>;
}

export interface ScheduledTask {
  id: string;
  name: string;
  trigger_type: string;
  command_text: string;
  enabled: boolean;
  status: string;
  next_run_at?: string | null;
  last_result?: string | null;
}

export interface SavedMacro {
  id: string;
  name: string;
  description: string;
  trigger_phrase?: string | null;
  steps: any[];
  run_count: number;
}
