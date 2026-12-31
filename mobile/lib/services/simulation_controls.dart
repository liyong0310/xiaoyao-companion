/// 调试模拟开关抽象。
///
/// 由 Mock 阶段的 `MockSettings` 实现；`AppController` 仅依赖本抽象，
/// 真实服务阶段可传 `null`，界面会隐藏「Mock 调试」开关。
abstract class SimulationControls {
  bool get simulateFailure;

  set simulateFailure(bool value);
}
