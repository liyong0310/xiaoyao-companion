// ============================================================================
// 小药陪伴机器人 —— 腹部药仓托盘 + 腹甲翻盖 P-11（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；整机坐标（x 前，y 右，z 上）。
// 作用：位于大猩猩腹部前方（开口约 130(W y) x 90(H z) x 70(D x)），托盘固定于
//       躯干内壁，腹甲翻盖下铰链向下翻开 ≤100°，向前取放药盒。翻盖面板位于托盘前缘外
//       0.5mm（x 105.5..109.5），铰链轴在托盘前缘外/底面下（x=107, z=144.5），托盘耳与
//       翻盖筒沿 y 交错（5mm 间隙），三维不穿透、可翻转。托盘内设长圆孔
//       滑轨/绑带槽适配不同药盒；Q26 已定药盒为独立设备、外置安装、机器人电池供电、不需 MCU 扩展接口：
//       仅预留 2P 供电连接器/走线开孔与 Ø14 走线孔（不预留 4P 信号/串口/MCU 扩展接口）。
// 注意：1) 药盒实际外形/重量/安装孔/供电接口待主人规格书或测量，本件为可调
//       占位设计，不固化药盒接口尺寸；2) 接口/协议待与终端开发/硬件嵌入式/
//       主人对齐；3) part 变量可选 "tray" / "lid" / "both" 分别导出打印；
//       4) 已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

part = "both"; // "tray" | "lid" | "both"

module belly_tray() {
    difference() {
        union() {
            // 托盘主体中心 (70, 0)，x 35..105, y -65..65, z 150..240
            translate([belly_x0 + belly_open_d / 2, 0, belly_z0])
                rbox(belly_open_d, belly_open_w, belly_open_h, 6);
            // 前方下铰链耳（沿 y 交错：-30, 0, +30；轴心在托盘前缘外/底面下，与托盘体留净空）
            // 支撑耳把铰链耳连接到托盘底面（x 96..105, z 143.5..153.5；位于托盘耳同 y 区段）
            for (hy = belly_tray_hinge_ys) {
                translate([belly_hinge_x, hy, belly_hinge_z])
                    rotate([90, 0, 0]) cylinder(h = belly_hinge_w, d = belly_hinge_od, center = true);
                translate([belly_x0 + belly_open_d - 9, hy - belly_hinge_w / 2, belly_hinge_z - 1])
                    cube([9, belly_hinge_w, 10]);
            }
            // 后部 4x M3 安装耳
            for (dy = [-55, 55], dz = [15, 75]) {
                translate([belly_x0 - 8, dy - 8, belly_z0 + dz - 4])
                    cube([10, 16, 8]);
            }
        }
        // 内腔（前/上开放，保留 3mm 底板）
        translate([belly_x0 + wall, belly_y0 + wall, belly_z0 + wall])
            cube([belly_open_d + 10, belly_open_w - 2 * wall, belly_open_h + 10]);

        // 托盘底长圆孔滑轨（4 条，沿 x，适配可调位置/绑带）
        for (yy = [-52, -28, 28, 52]) {
            translate([belly_x0 + 18, yy - 2.5, belly_z0 - 1])
                cube([48, 5, wall + 3]);
        }
        // 侧壁绑带槽（左右各 2 条）
        for (s = [-1, 1], zz = [165, 205]) {
            translate([belly_x0 + 25, s > 0 ? 57 : -73, zz])
                cube([40, 16, 5]);
        }
        // 右侧预留 2P 供电连接器/走线开孔（Q26：无 4P 信号/MCU 扩展接口；占位 20x12）
        translate([belly_x0 + 45, 57, belly_z0 + 20])
            cube([20, 20, 12]);
        // 后壁 Ø14 走线孔（经胶圈）
        translate([belly_x0 - 2, 0, belly_z0 + 65])
            rotate([0, 90, 0]) cylinder(h = 12, d = 14);
        // 后部 M3 安装孔
        for (dy = [-55, 55], dz = [15, 75]) {
            translate([belly_x0 - 9, dy, belly_z0 + dz])
                rotate([0, 90, 0]) cylinder(h = 14, d = m3_hole_d);
        }
        // 铰链销孔（逐耳贯穿，Ø4.5 供 Ø4 销；两端各多伸 1mm）
        for (hy = belly_tray_hinge_ys) {
            translate([belly_hinge_x, hy, belly_hinge_z])
                rotate([90, 0, 0]) cylinder(h = belly_hinge_w + 2, d = belly_hinge_pin_d, center = true);
        }
    }
}

module belly_lid() {
    difference() {
        union() {
            // 腹甲翻盖面板：位于托盘前缘外 0.5mm（x 105.5..109.5）、z 150..244、y ±68
            // 局部 x→世界 y（136），局部 y→世界 z（94），局部 z→世界 x（厚 4）
            translate([belly_lid_x0, 0, belly_lid_z0 + (belly_lid_z1 - belly_lid_z0) / 2])
                rotate([0, 0, 90]) rotate([90, 0, 0])
                    rprism(belly_open_w + 6, belly_lid_z1 - belly_lid_z0, belly_lid_t, 10);
            // 底部铰链筒（沿 y 交错：-45, -15, +15, +45；与托盘耳交错，不重合）
            // 铰链连接叶：从铰链筒连到面板底部（x 105.5..112, z 144.5..151，位于翻盖筒同 y 区段）
            for (hy = belly_lid_hinge_ys) {
                translate([belly_hinge_x, hy, belly_hinge_z])
                    rotate([90, 0, 0]) cylinder(h = belly_hinge_w, d = belly_hinge_od, center = true);
                translate([belly_lid_x0, hy - belly_hinge_w / 2, belly_hinge_z])
                    cube([belly_hinge_x + belly_hinge_od / 2 - belly_lid_x0,
                          belly_hinge_w,
                          belly_lid_z0 + 1 - belly_hinge_z]);
            }
        }
        // 顶部指扣凹槽（切入面板上缘）
        translate([belly_lid_x0 - 1, -18, belly_lid_z1 - 8])
            cube([belly_lid_t + 2, 36, 10]);
        // 铰链销孔（逐筒贯穿，Ø4.5 供 Ø4 销；与托盘耳同轴）
        for (hy = belly_lid_hinge_ys) {
            translate([belly_hinge_x, hy, belly_hinge_z])
                rotate([90, 0, 0]) cylinder(h = belly_hinge_w + 2, d = belly_hinge_pin_d, center = true);
        }
        // 可选透气/观察小孔（贯通面板）
        for (yy = [-30, -15, 0, 15, 30], zz = [170, 190, 210]) {
            translate([belly_lid_x0 - 1, yy, zz])
                rotate([0, 90, 0]) cylinder(h = belly_lid_t + 2, d = 4);
        }
    }
}

if (part == "tray" || part == "both") belly_tray();
if (part == "lid" || part == "both") {
    if (part == "both") translate([0, 0, 120]) belly_lid(); // 打印排版偏移
    else belly_lid();
}
