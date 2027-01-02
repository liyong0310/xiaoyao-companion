// ============================================================================
// 小药陪伴机器人 —— 长臂 P-19（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标：肩部原点 (0,0,0)，
// 手臂沿 -z 垂下（装配时位于躯干两侧 y≈±145，z 150~320）。
// 作用：宽肩 + 长臂静态装饰/配饰壳体（肩帽 + 上臂 + 前臂 + 圆润手部），轻量化中空，
//       2x M3 固定在躯干肩部加强座；不遮挡轮组/腹部药仓/急停/进风。左右对称
//       （导出镜像或旋转即可）。
// 注意：1) 非关节活动件；2) 壁厚 2.5 / 肋板或 15~20% 填充，单臂约 0.1~0.15kg；
//       3) 可做轻微左右手造型差异（原创）；4) 本环境未安装 OpenSCAD，未经渲染验证。
// ============================================================================
include <common/params.scad>

module arm_solid() {
    // 肩帽（椭球）
    translate([0, 0, -20]) scale([30, 28, 32]) sphere(r = 1);
    // 上臂（hull 圆柱/球过渡）
    hull() {
        translate([0, 0, -25]) sphere(r = 26);
        translate([6, 0, -95]) sphere(r = 23);
    }
    // 前臂
    hull() {
        translate([6, 0, -95]) sphere(r = 23);
        translate([16, 0, -155]) sphere(r = 21);
    }
    // 手部（圆润）
    hull() {
        translate([16, 0, -155]) sphere(r = 21);
        translate([22, 0, -180]) scale([26, 24, 22]) sphere(r = 1);
    }
    // 三个圆润指节（位于手部底面，略微凸出）
    for (yy = [-12, 0, 12]) {
        translate([22, yy, -198]) scale([13, 6, 10]) sphere(r = 1);
    }
}

module arm_hollow() {
    // 内部中空腔（壁厚 ≥2.5）：各段与外形同心过渡，手部空腔与手部外形同中心 (22,0,-180)
    hull() {
        translate([0, 0, -35]) sphere(r = 21);
        translate([6, 0, -95]) sphere(r = 18);
    }
    hull() {
        translate([6, 0, -95]) sphere(r = 18);
        translate([16, 0, -155]) sphere(r = 16);
    }
    // 腕部过渡（外壳在 (16,0,-155) r21 至手部椭球之间；内腔留 ≥3mm 壁厚）
    hull() {
        translate([16, 0, -155]) sphere(r = 15);
        translate([22, 0, -175]) sphere(r = 14);
    }
    // 手部内腔：与外形同心（外形中心 (22,0,-180)，半径 26/24/22 → 内腔 20/16/15，壁厚 ≥6）
    translate([22, 0, -180]) scale([20, 16, 15]) sphere(r = 1);
}

module arm() {
    difference() {
        arm_solid();
        arm_hollow();
        // 肩部 2x M3 固定孔（用于固定在躯干肩部加强座）
        for (yy = [-12, 12]) {
            translate([0, yy, -8]) cylinder(h = 30, d = m3_hole_d, center = true);
        }
        // 指缝（手部底面指节之间）
        for (yy = [-6, 6]) {
            translate([22, yy, -204]) rotate([0, 90, 0]) cylinder(h = 34, d = 3, center = true);
        }
    }
}

arm();
