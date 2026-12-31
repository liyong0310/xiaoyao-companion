import 'package:material_ui/material_ui.dart';

import '../config/config_validator.dart';
import '../models/jetson_config.dart';
import '../state/app_controller.dart';
import '../widgets/connection_status_badge.dart';

/// 连接配置页：配置并本地保存 Jetson 地址、端口、视频流路径与访问令牌。
class ConnectionPage extends StatefulWidget {
  const ConnectionPage({super.key, required this.controller});

  final AppController controller;

  @override
  State<ConnectionPage> createState() => _ConnectionPageState();
}

class _ConnectionPageState extends State<ConnectionPage> {
  final GlobalKey<FormState> _formKey = GlobalKey<FormState>();
  late final TextEditingController _hostController;
  late final TextEditingController _portController;
  late final TextEditingController _streamPathController;
  late final TextEditingController _authTokenController;

  @override
  void initState() {
    super.initState();
    final config = widget.controller.config;
    _hostController = TextEditingController(text: config?.host ?? '');
    _portController = TextEditingController(
      text: config?.port.toString() ?? '8080',
    );
    _streamPathController = TextEditingController(
      text: config?.streamPath ?? '/stream',
    );
    _authTokenController = TextEditingController(
      text: config?.authToken ?? '',
    );
  }

  @override
  void dispose() {
    _hostController.dispose();
    _portController.dispose();
    _streamPathController.dispose();
    _authTokenController.dispose();
    super.dispose();
  }

  JetsonConfig _buildConfig() {
    final streamPath = _streamPathController.text.trim();
    final token = _authTokenController.text.trim();
    return JetsonConfig(
      host: _hostController.text.trim(),
      port: int.parse(_portController.text.trim()),
      streamPath: streamPath.isEmpty ? '/stream' : streamPath,
      authToken: token.isEmpty ? null : token,
    );
  }

  Future<void> _testConnection() async {
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final config = _buildConfig();
    final messenger = ScaffoldMessenger.of(context);
    final result = await widget.controller.testConnection(config);
    if (!mounted) return;
    messenger.showSnackBar(SnackBar(content: Text(result.message)));
  }

  Future<void> _saveConfig() async {
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final config = _buildConfig();
    final messenger = ScaffoldMessenger.of(context);
    await widget.controller.saveConfig(config);
    if (!mounted) return;
    messenger.showSnackBar(const SnackBar(content: Text('配置已保存到本机')));
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return ListenableBuilder(
      listenable: widget.controller,
      builder: (context, _) {
        final status = widget.controller.connectionStatus;
        final connecting = status.isConnecting;
        final current = widget.controller.config;
        return Scaffold(
          appBar: AppBar(title: const Text('连接配置')),
          body: SafeArea(
            child: Form(
              key: _formKey,
              child: ListView(
                padding: const EdgeInsets.all(16),
                children: [
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Row(
                        children: [
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  '当前连接状态',
                                  style: theme.textTheme.titleSmall,
                                ),
                                const SizedBox(height: 4),
                                Text(
                                  current == null
                                      ? '尚未配置 Jetson 地址'
                                      : current.displayAddress,
                                  style: theme.textTheme.bodyMedium,
                                ),
                              ],
                            ),
                          ),
                          ConnectionStatusBadge(status: status),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),
                  TextFormField(
                    key: const Key('host-field'),
                    controller: _hostController,
                    decoration: const InputDecoration(
                      labelText: 'Jetson 地址',
                      hintText: '例如 192.168.1.50 或 jetson.local',
                      helperText: '仅填写 IP 或主机名，不含 http:// 与端口',
                      prefixIcon: Icon(Icons.computer_outlined),
                    ),
                    validator: ConfigValidator.validateHost,
                    keyboardType: TextInputType.url,
                    textInputAction: TextInputAction.next,
                    autocorrect: false,
                  ),
                  const SizedBox(height: 12),
                  TextFormField(
                    key: const Key('port-field'),
                    controller: _portController,
                    decoration: const InputDecoration(
                      labelText: '端口',
                      hintText: '1-65535',
                      prefixIcon: Icon(Icons.numbers),
                    ),
                    validator: ConfigValidator.validatePort,
                    keyboardType: TextInputType.number,
                    textInputAction: TextInputAction.next,
                  ),
                  const SizedBox(height: 12),
                  TextFormField(
                    key: const Key('stream-path-field'),
                    controller: _streamPathController,
                    decoration: const InputDecoration(
                      labelText: '视频流路径（可选）',
                      hintText: '/stream',
                      prefixIcon: Icon(Icons.stream),
                    ),
                    validator: ConfigValidator.validateStreamPath,
                    textInputAction: TextInputAction.next,
                  ),
                  const SizedBox(height: 12),
                  TextFormField(
                    key: const Key('auth-token-field'),
                    controller: _authTokenController,
                    decoration: const InputDecoration(
                      labelText: '访问令牌（可选）',
                      hintText: '后续接口鉴权用，仅保存在本机',
                      prefixIcon: Icon(Icons.key_outlined),
                    ),
                    validator: ConfigValidator.validateAuthToken,
                    obscureText: true,
                    autocorrect: false,
                    enableSuggestions: false,
                  ),
                  const SizedBox(height: 20),
                  Row(
                    children: [
                      Expanded(
                        child: FilledButton.icon(
                          key: const Key('test-connection-button'),
                          onPressed: connecting ? null : _testConnection,
                          icon: connecting
                              ? const SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                  ),
                                )
                              : const Icon(Icons.lan_outlined),
                          label: Text(connecting ? '测试中…' : '测试连接'),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: OutlinedButton.icon(
                          key: const Key('save-config-button'),
                          onPressed: connecting ? null : _saveConfig,
                          icon: const Icon(Icons.save_outlined),
                          label: const Text('保存配置'),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    '配置仅保存在本机，不会上传；接入真实接口前请与 Jetson 端确认协议、端口与鉴权方式。',
                    style: theme.textTheme.bodySmall,
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}
