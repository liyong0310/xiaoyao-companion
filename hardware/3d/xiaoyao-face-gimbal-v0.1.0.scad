// ============================================================================
// 小药陪伴机器人 —— 面部云台 / 面部模块支架 P-04（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；整机坐标（x 前，y 右，z 上）。
// 作用：头部内 2DOF 云台：颈部 pan 舵机座/转盘 + 面部模块（摄像头居中 + 双眼 LED 环）
//       + tilt 舵机座/摇篮支架 + 机械限位/托挡 + 走线孔。面罩带（P-05）在 x≈+92。
// 注意：1) 舵机型号/法兰/尺寸待选型（B4），本脚本以占位尺寸参数化，实际按舵机
//       规格书修改；2) 摄像头视窗/孔位待 TTQ_4K 实测；3) 面部模块 pan ±90° 时
//       需与头壳内腔（净半径约 85~90mm）和面罩弧 ±100° 实拍校核；
//       4) 已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

// 占位舵机尺寸（待选型）
servo_len = 42;   // 沿输出轴方向的长边/宽度占位
servo_wid = 21;   // 厚度占位
servo_hgt = 36;   // 高度占位

module face_panel() {
    // 面部模块面板：120(y) x 64(z) x 6(x)，中心 (60, 0, 412)
    translate([face_plate_x - face_t / 2, -face_w / 2, face_plate_z - face_h / 2])
        cube([face_t, face_w, face_h]);
    // 面板两侧弧形/圆角过渡凸台（简化）
    for (s = [-1, 1]) {
        translate([face_plate_x - 6, s * 56, face_plate_z])
            rotate([90, 0, 0]) cylinder(h = 10, d = 34, center = true);
    }
}

module face_gimbal() {
    union() {
        // ---- 颈部 pan 基座（z 330..341，坐落于躯干顶 z=torso_z1=330；OD = neck_hole_d - 2*tol = 99.3，
        //      与 Ø100 颈部开口单边配合间隙 0.35mm，避免零间隙与悬空）----
        translate([0, 0, torso_z1]) cylinder(h = 11, d = neck_hole_d - 2 * tol);
        // pan 转盘（z 341..347，Ø70）
        translate([0, 0, 341]) cylinder(h = 6, d = 70);
        // 立柱/支架（连接转盘到面部模块，简化 U 形）
        translate([10, -34, 346]) cube([30, 6, 72]);
        translate([10, 28, 346]) cube([30, 6, 72]);
        translate([10, -34, 400]) cube([30, 68, 8]);
        // tilt 轴座（沿 y，两侧）
        for (s = [-1, 1]) {
            translate([face_plate_x - 8, s * 30, face_plate_z])
                rotate([90, 0, 0]) cylinder(h = 12, d = 26, center = true);
        }
        // 面部模块面板
        face_panel();
        // 机械限位/托挡销（pan 限位 2 根；tilt 托挡 2 根）
        for (s = [-1, 1]) {
            translate([25, s * 32, 341]) cylinder(h = 10, d = 5);           // pan 止挡
            translate([face_plate_x - 4, s * 36, 420]) rotate([0, 0, 0])
                cube([10, 8, 14], center = true);                          // tilt 托挡
        }
    }
}

module face_gimbal_cuts() {
    // pan 舵机占位槽（基座中央）
    translate([-servo_len / 2, -servo_wid / 2, 328])
        cube([servo_len, servo_wid, 38]);
    // tilt 舵机占位槽（支架中央）
    translate([18, -servo_wid / 2, face_plate_z - 12])
        cube([servo_hgt, servo_wid, 24]);
    // 摄像头视窗（居中，沿 x 贯通；Ø24 占位，待实测）
    translate([40, 0, face_plate_z])
        rotate([0, 90, 0]) cylinder(h = 40, d = cam_hole_d);
    // 双眼 LED 导光环孔（y=±38，z=418）
    for (s = [-1, 1]) {
        translate([40, s * led_ring_y, led_ring_z])
            rotate([0, 90, 0]) cylinder(h = 40, d = led_ring_id + 2);
        translate([face_plate_x - 10, s * led_ring_y, led_ring_z])
            rotate([0, 90, 0]) cylinder(h = 30, d = led_ring_od + 2);
    }
    // 摄像头固定 4x M2 长圆孔近似（Ø2.2）
    for (dy = [-16, 16], dz = [-14, 14]) {
        translate([40, dy, face_plate_z + dz])
            rotate([0, 90, 0]) cylinder(h = 40, d = m2_hole_d);
    }
    // 走线孔（基座中心与支架）
    translate([0, 0, 328]) cylinder(h = 24, d = 12);
    translate([16, 0, 380]) rotate([0, 90, 0]) cylinder(h = 30, d = 8);
}

difference() {
    face_gimbal();
    face_gimbal_cuts();
}
