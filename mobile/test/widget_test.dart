// 占位首页的基础 widget 测试。
import 'package:flutter_test/flutter_test.dart';

import 'package:xiaoyao_mobile/main.dart';

void main() {
  testWidgets('占位首页正常渲染', (WidgetTester tester) async {
    await tester.pumpWidget(const XiaoyaoApp());

    expect(find.text('小遥'), findsOneWidget);
    expect(find.textContaining('占位首页'), findsOneWidget);
  });
}
