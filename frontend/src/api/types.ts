/**
 * Short names for the generated API models. No new shapes are declared here (api.md 10): every
 * type is an alias into `generated/schema.ts`, and nothing outside `src/api/` imports from there.
 */
import type { components } from './generated/schema.ts';

type Schemas = components['schemas'];

export type Alarm = Schemas['Alarm'];
export type AlarmsInfo = Schemas['AlarmsInfo'];
export type Bootstrap = Schemas['Bootstrap'];
export type CapabilityStatus = Schemas['CapabilityStatus'];
export type ConfigChange = Schemas['ConfigChange'];
export type ConfigView = Schemas['ConfigView'];
export type Confirmation = Schemas['Confirmation'];
export type ControlClientMessage = Schemas['ControlClientMessage'];
export type ControlServerMessage = Schemas['ControlServerMessage'];
export type ControlState = Schemas['ControlState'];
export type ControlSettings = Schemas['ControlSettings'];
export type DiagnosticsRequest = Schemas['DiagnosticsRequest'];
export type ErrorBody = Schemas['ErrorBody'];
export type ErrorCode = Schemas['ErrorCode'];
export type ErrorResponse = Schemas['ErrorResponse'];
export type Event = Schemas['Event'];
export type FeedbackInfo = Schemas['FeedbackInfo'];
export type Health = Schemas['Health'];
export type HealthInfo = Schemas['HealthInfo'];
export type JointJog = Schemas['JointJog'];
export type JointDescriptor = Schemas['JointDescriptor'];
export type JointLimitsRequest = Schemas['JointLimitsRequest'];
export type LinkInfo = Schemas['LinkInfo'];
export type MotionState = Schemas['MotionState'];
export type OperationAccepted = Schemas['OperationAccepted'];
export type OperationInfo = Schemas['OperationInfo'];
export type PayloadInfo = Schemas['PayloadInfo'];
export type CartesianStepRequest = Schemas['CartesianStepRequest'];
export type Plan = Schemas['Plan'];
export type PlotMessage = Schemas['PlotMessage'];
export type Pong = Schemas['Pong'];
export type RecordingInfo = Schemas['RecordingInfo'];
export type RecordingList = Schemas['RecordingList'];
export type RobotDescriptor = Schemas['RobotDescriptor'];
export type RobotState = Schemas['RobotState'];
export type RobotStateName = RobotState['state'];
export type RunPlan = Schemas['RunPlan'];
export type SelfTestCheck = Schemas['SelfTestCheck'];
export type SelfTestCondition = Schemas['SelfTestCondition'];
export type SelfTestRequest = Schemas['SelfTestRequest'];
export type SelfTestResult = Schemas['SelfTestResult'];
export type SelfTestStatus = Schemas['SelfTestStatus'];
export type SimControl = Schemas['SimControl'];
export type SimResult = Schemas['SimResult'];
export type SpeedSetting = Schemas['SpeedSetting'];
export type StartRecording = Schemas['StartRecording'];
export type StateMessage = Schemas['StateMessage'];
export type StoredFile = Schemas['StoredFile'];
export type TelemetryClientMessage = Schemas['TelemetryClientMessage'];
export type TelemetryServerMessage = Schemas['TelemetryServerMessage'];
