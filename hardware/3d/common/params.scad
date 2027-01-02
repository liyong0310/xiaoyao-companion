// ============================================================================
// 小药陪伴机器人 —— OpenSCAD 共享参数（v0.1.0）
// 造型：原创拟人大猩猩形象（主人 2027-01-02 最终决定）；原创设计，未引用任何
//       第三方模型/图纸，不模仿任何既有 IP。
// 版权标注：内部资料，保留所有权利（主人 2027-01-02 确认 A8，许可证暂未定）。
// 说明：所有尺寸为结构初稿基线（单位 mm），待主人确认/选型/实测后修改；本脚本
//       仅参数化建模源文件，不提交 STL/STEP 大二进制。
// 坐标系：x 向前为正（面罩方向），y 向右为正（机器人自身右侧），z 向上为正。
// ============================================================================

$fn = 48;
eps = 0.01;

// ---- 底座（底盘仓） ----
base_l = 320;          // x: -160..+160
base_w = 260;          // y: -130..+130
base_z0 = 25;          // 离地间隙
base_z1 = 105;         // 底座顶
bottom_t = 4;          // 底板厚（z 25..29）
wall = 3;              // 外壳壁厚
corner_r = 12;
floor_top = 29;

// ---- 轮系 ----
wheel_d = 80;
wheel_w = 30;
wheel_x = -15;
wheel_track = 224;
wheel_y = wheel_track / 2; // 112
wheel_arch_r = 46;
caster_front_x = 130;
caster_rear_x = -140;
caster_wheel_d = 40;
caster_h = 55;
caster_slot_l = 55;
caster_slot_w = 48;

// ---- 躯干（宽肩桶形） ----
torso_z0 = 105;
torso_z1 = 330;
torso_bot_rx = 100; torso_bot_ry = 115;   // z=105
torso_belly_rx = 105; torso_ry_belly = 120; // z=190
torso_shoulder_rx = 105; torso_shoulder_ry = 142; // z=300
torso_top_rx = 95; torso_top_ry = 125;    // z=330
// 颈部单一参数：躯干顶部开口、头部底部开口、面部云台 pan 基座外径均对齐 Ø100
neck_hole_d = 100;

// ---- 胯部过渡罩 ----
pelvis_z0 = 105;
pelvis_z1 = 160;
pelvis_rx = 130;
pelvis_ry = 120;

// ---- 头部与面部云台 ----
head_cx = 0; head_cy = 0; head_cz = 410;
head_rx = 90; head_ry = 100; head_rz = 85; // 外廓 180x200x170
visor_z0 = 380; visor_z1 = 445;
visor_arc = 200;        // 前方 ±100°
visor_r = 92;
visor_thickness = 2.2;

face_axis_x = 0; face_axis_y = 0; // pan 垂直轴位置
face_plate_x = 60;      // 面屏中心距 pan 轴前伸
face_plate_z = 412;
face_w = 120;           // 面屏宽（y）
face_h = 64;            // 面屏高（z）
face_t = 6;
cam_hole_d = 24;        // 摄像头视窗预留（待实测）
led_ring_od = 22;
led_ring_id = 14;
led_ring_y = 38;        // 双眼 y=±38
led_ring_z = 418;
pan_limit_deg = 90;     // 占位；机械限位略保守
tilt_up_deg = 60;
tilt_down_deg = 20;

// ---- 右肩急停 / 左胸配饰键 / 胸口灯 ----
estop_x = -10;
estop_y = 115;
estop_z = 330;          // 右肩顶部（局部加强座）
estop_hole_d = 22;
estop_boss_d = 55;
estop_bezel = 60;
accent_x = 92;          // 左胸前（表面近似 x）
accent_y = -75;
accent_z = 275;
accent_ring_od = 34;
accent_hole_d = 14;
chest_led_y = 60;
chest_led_z = 290;
oled_w = 30;
oled_h = 15;

// ---- 腹部药仓（翻盖） ----
belly_open_w = 130;     // y 宽
belly_open_h = 90;      // z 高
belly_open_d = 70;      // x 深
belly_y0 = -65;
belly_z0 = 150;
belly_x0 = 35;          // 前表面内深
hinge_z = 150;
door_open_deg = 100;
// 腹部药仓下铰链：托盘耳与翻盖筒沿 y 轴交错布置，共用同一销轴；
// 销轴中心位于托盘前缘外（x=107）、托盘底面下（z=144.5），铰链筒顶 z=149.5 与托盘底 z=150 留 0.5mm；
// 翻盖面板位于托盘前缘外 0.5mm（x=105.5..109.5，z=150..244），与托盘主体/铰链耳留让位净空。
belly_hinge_x = belly_x0 + belly_open_d + 2;  // 107
belly_hinge_z = belly_z0 - 5.5;               // 144.5
belly_hinge_w = 10;                           // 每个耳/筒沿 y 宽度
belly_hinge_od = 10;                          // 耳/筒外径
belly_hinge_pin_d = 4.5;                      // 销轴孔（销 Ø4）
belly_tray_hinge_ys = [-30, 0, 30];           // 托盘铰链耳中心 y
belly_lid_hinge_ys = [-45, -15, 15, 45];      // 翻盖铰链筒中心 y（与托盘交错，间隙 5mm）
belly_lid_x0 = belly_x0 + belly_open_d + 0.5; // 105.5（距托盘前缘 0.5mm）
belly_lid_t = 4;                              // 翻盖面板厚
belly_lid_z0 = belly_z0;                      // 150（距铰链筒顶 0.5mm）
belly_lid_z1 = belly_z0 + belly_open_h + 4;   // 244
belly_lid_y_half = belly_open_w / 2 + 3;      // 68

// ---- 胸口扬声器 / 左肩 M260C / 出风 ----
speaker_y = 32;
speaker_z0 = 250;
speaker_z1 = 315;
mic_x = -65;
mic_y = -140;
mic_z = 300;
exhaust_z0 = 258;
exhaust_z1 = 312;

// ---- 底座内 / 躯干内设备占位 ----
// 电池托盘高度 74：装配顶面 z=29+74=103，低于 base_z1=105 留 2mm 间隙（原 80 会顶到 109）
battery_l = 120; battery_w = 60; battery_h = 74;
battery_x = -45; battery_y = 0; battery_z = 29;
// 电池托盘四角安装耳（与 chassis-lower 底板孔同源）：局部中心 (±62, ±32)，底面 z=0
battery_ear_x = battery_l / 2 + 2;   // 62
battery_ear_y = battery_w / 2 + 2;   // 32
battery_ear_size = 18;
battery_ear_h = 6;
// 底盘 MCU 板（约 70x50，中心 x=63；孔距 60x36；板框 x 28..98, y -25..25；
// 与电池托盘安装耳最大 x=26 留 2mm，与中路 ToF 过线孔 (98,32) 留 3.0mm）
mcu_center_x = 63; mcu_center_y = 0;
mcu_hole_dx = 30; mcu_hole_dy = 18;
mcu_board_l = 70; mcu_board_w = 50;
// 底板电池线/充电线过孔（避开托盘壁、托盘安装耳、MCU 板、万向轮槽与其它孔）
battery_wire_front_x = battery_x + 66; // 21
battery_wire_front_y = 50;
battery_wire_rear_x = battery_x - 70;  // -115
battery_wire_rear_y = 50;
battery_wire_d = 10;
// 星型地汇接端子 M3 孔（底板实体区，避开后万向轮槽 x[-167.5,-112.5], y[-24,24]）
ground_star_x = -100;
ground_star_y = 50;
// 急停硬回路安全继电器座孔中心 y
relay_hole_y = -65;
esp_bay_l = 75; esp_bay_w = 65; esp_bay_h = 53;
// ESP32 仓四角安装耳：局部中心 (±39.5, ±34.5)，底面 z=0
esp_ear_x = esp_bay_l / 2 + 2;       // 39.5
esp_ear_y = esp_bay_w / 2 + 2;       // 34.5
esp_ear_size = 16;
esp_ear_h = 6;
// 盖板螺柱与盖板螺钉同位（盒内角柱 Ø8；避开圆角与内腔）
esp_screw_x = esp_bay_l / 2 - 6;     // 31.5
esp_screw_y = esp_bay_w / 2 - 6;     // 26.5
esp_boss_d = 8;
gimbal_bay_l = 60; gimbal_bay_w = 70; gimbal_bay_h = 60;

// ---- 前向避障 / 防跌落 ----
// Q27（2027-01-02 主人确认）：ToF + 超声波组合，前向 3 路 + 下视防跌落 1 路；
// 阈值占位 D_stop=300mm / D_slow=500mm（固件侧，实机标定）
tof_ys = [-90, 0, 90];
tof_z = 45;
tof_d = 14;
// 下视防跌落 1 路：底座前部底面开孔/安装位（避让前万向轮槽、驱动/MCU/继电器/过线孔）
cliff_drop_x = 112;
cliff_drop_y = -55;
cliff_drop_d = 14;
// 前向传感器走线孔：左右路 (135, ±90) 避开驱动板孔与防跌落孔；
// 中路 (98, 32) 避开前万向轮槽、MCU 板、驱动板与托盘
tof_wire_x_side = 135;
tof_wire_x_center = 98;
tof_wire_y_center = 32;

// ---- 打印/装配 ----
tol = 0.35;
insert_d = 4.6;
insert_h = 5.0;
m3_hole_d = 3.2;
m3_head_d = 6.4;
m2_hole_d = 2.2;
m2_5_hole_d = 2.7;

// ============================================================================
// 通用几何辅助模块
// ============================================================================
module rrect(lx, ly, r) {
    offset(r = r) square([lx - 2 * r, ly - 2 * r], center = true);
}

module rprism(lx, ly, h, r) {
    linear_extrude(height = h) rrect(lx, ly, r);
}

module rbox(lx, ly, h, r) {
    rprism(lx, ly, h, r);
}

// 椭圆薄盘（用于 hull 形成椭球/变截面壳）
module ellipse_disc(z, rx, ry) {
    translate([0, 0, z]) scale([rx, ry, 1]) cylinder(h = 0.02, r = 1, center = false);
}

module hole_z(d, h, x, y, z) {
    translate([x, y, z]) cylinder(h = h, d = d, center = false);
}

module slot_y(d, len, x, z, y) {
    translate([x, y, z]) rotate([90, 0, 0]) cylinder(h = len, d = d, center = true);
}

module slot_x(d, len, y, z, x) {
    translate([x, y, z]) rotate([0, 90, 0]) cylinder(h = len, d = d, center = true);
}
