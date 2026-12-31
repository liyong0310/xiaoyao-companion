import 'package:material_ui/material_ui.dart';

import '../config/config_validator.dart';
import '../domain/jetson_config.dart';
import '../state/app_controller.dart';
import '../widgets/app_snackbar.dart';
import '../widgets/connection_status_badge.dart';

/// 连接配置页：配置并本地保存 Jetson 地址、端口、视频流路径、访问令牌与 TLS 开关。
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
  bool _obscureToken = true;
  bool _useTls = false;
  bool _testing = false;
  bool _saving = false;

  @override
  void initState() {
    super.initState();
    final config = widget.controller.config;
    _hostController = TextEditingController(text: config?.host ?? '');
    _portController = TextEditingController(
      text: config?.port.toString() ?? '8080',
    );
    _streamPathController = TextEditingController(
      text: config?.streamPath ?? '',
    );
    _authTokenController = TextEditingController(
      text: config?.authToken ?? '',
    );
    _useTls = config?.useTls ?? false;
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
      streamPath: streamPath,
      authToken: token.isEmpty ? null : token,
      useTls: _useTls,
    );
  }

  Future<void> _testConnection() async {
    if (_testing || _saving) return;
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final config = _buildConfig();
    setState(() => _testing = true);
    final result = await widget.controller.testConnection(config);
    if (!mounted) return;
    setState(() => _testing = false);
    showResultSnackBar(context, result.message, success: result.success);
  }

  Future<void> _saveConfig() async {
    if (_saving || _testing) return;
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final config = _buildConfig();
    setState(() => _saving = true);
    final saved = await widget.controller.saveConfig(config);
    if (!mounted) return;
    setState(() => _saving = false);
    showResultSnackBar(
      context,
      saved
          ? '配置已保存到本机'
          : (widget.controller.lastError ?? '保存配置失败，请稍后重试'),
      success: saved,
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return ListenableBuilder(
      listenable: widget.controller,
      builder: (context, _) {
        final status = widget.controller.connectionStatus;
        final connecting = status.isConnecting;
        final busy = connecting || _testing || _saving;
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
                                  '当前已保存配置',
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
                      helperText: '仅填写 IPv4 或主机名，不含 http://、IPv6 与端口',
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
                      hintText: '/api/v1/camera/stream',
                      helperText:
                          r'留空默认 /api/v1/camera/stream；填写时需以 / 开头，不能含 //、.. 或 \',
                      prefixIcon: Icon(Icons.stream),
                    ),
                    validator: ConfigValidator.validateStreamPath,
                    textInputAction: TextInputAction.next,
                  ),
                  const SizedBox(height: 12),
                  TextFormField(
                    key: const Key('auth-token-field'),
                    controller: _authTokenController,
                    decoration: InputDecoration(
                      labelText: '访问令牌（可选）',
                      hintText: '仅保存在系统安全存储，不写入普通配置文件',
                      prefixIcon: const Icon(Icons.key_outlined),
                      suffixIcon: IconButton(
                        key: const Key('toggle-token-visibility'),
                        tooltip: _obscureToken ? '显示令牌' : '隐藏令牌',
                        onPressed: () =>
                            setState(() => _obscureToken = !_obscureToken),
                        icon: Icon(
                          _obscureToken
                              ? Icons.visibility_outlined
                              : Icons.visibility_off_outlined,
                        ),
                      ),
                    ),
                    validator: ConfigValidator.validateAuthToken,
                    obscureText: _obscureToken,
                    autocorrect: false,
                    enableSuggestions: false,
                  ),
                  const SizedBox(height: 12),
                  Card(
                    child: SwitchListTile(
                      key: const Key('use-tls-switch'),
                      secondary: const Icon(Icons.lock_outline),
                      title: const Text('使用 HTTPS/TLS'),
                      subtitle: const Text('开启后以 https:// 连接；默认 http:// 仅限可信局域网'),
                      value: _useTls,
                      onChanged: busy
                          ? null
                          : (value) => setState(() => _useTls = value),
                    ),
                  ),
                  const SizedBox(height: 20),
                  Row(
                    children: [
                      Expanded(
                        child: FilledButton.icon(
                          key: const Key('test-connection-button'),
                          onPressed: busy ? null : _testConnection,
                          icon: (_testing || connecting)
                              ? const SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                  ),
                                )
                              : const Icon(Icons.lan_outlined),
                          label: Text(
                            (_testing || connecting) ? '测试中…' : '测试连接',
                          ),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: OutlinedButton.icon(
                          key: const Key('save-config-button'),
                          onPressed: busy ? null : _saveConfig,
                          icon: _saving
                              ? const SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                  ),
                                )
                              : const Icon(Icons.save_outlined),
                          label: Text(_saving ? '保存中…' : '保存配置'),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    '非敏感配置保存在应用支持目录，访问令牌写入系统安全存储（Android Keystore / iOS Keychain），不会上传。'
                    '默认按接口契约 v1.0 通过局域网 HTTP 连接（Android 仅 debug 构建放行明文，release 需开启 HTTPS/TLS），仅限可信网络使用。',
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
