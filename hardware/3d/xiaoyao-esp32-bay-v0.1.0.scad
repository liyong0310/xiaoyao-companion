// ============================================================================
// 小药陪伴机器人 —— ESP32 + 光耦隔离继电器仓体/盖 P-07（v0.1.0，原创大猩猩造型）
// 原创设计；内部资料，保留所有权利（A8）。单位 mm；局部坐标（打印方向：底面 z=0）。
// 作用：置于躯干后右下（独立小仓），外廓约 75 x 65 x 53（壁厚 3）；天线窗、USB/BOOT
//       调试窗、Ø8 走线孔、4x M3 铜柱；盖板与触点侧隔离标识。
// 修订 r2：内部铜柱孔 z -1..6（不与底面 z=0 共面）；新增 4 个内角螺柱（Ø8），
//       盖板螺钉孔与螺柱同位于 (±31.5, ±26.5)，远离盖板圆角；USB 窗避让角柱。
// 注意：1) ESP32/继电器模块尺寸待选型（B9）；2) 触点侧仅无源干接点并接 Jetson
//       电源键、不共地直连（已定红线）；3) 已用 OpenSCAD 2021.01 渲染验证（2027-01-02；STL 不入库）。
// ============================================================================
include <common/params.scad>

part = "both"; // "box" | "lid" | "both"

module esp_box() {
    difference() {
        union() {
            // 外壳（先挖内腔，再加内角螺柱与安装耳，保证螺柱位于内腔角落）
            difference() {
                rbox(esp_bay_l, esp_bay_w, esp_bay_h, 6);
                translate([-(esp_bay_l / 2 - wall), -(esp_bay_w / 2 - wall), wall])
                    cube([esp_bay_l - 2 * wall, esp_bay_w - 2 * wall, esp_bay_h + 2]);
            }
            // 四角盖板螺柱（Ø8，z 0..esp_bay_h，顶面与盒沿齐平 z=53，与盒壁/底相连）
            for (sx = [-1, 1], sy = [-1, 1]) {
                translate([sx * esp_screw_x, sy * esp_screw_y, 0])
                    cylinder(h = esp_bay_h, d = esp_boss_d);
            }
            // 四角底部 M3 安装耳（底面贴 z=0；局部中心 ±39.5, ±34.5）
            for (sx = [-1, 1], sy = [-1, 1]) {
                translate([sx * esp_ear_x, sy * esp_ear_y, esp_ear_h / 2])
                    cube([esp_ear_size, esp_ear_size, esp_ear_h], center = true);
            }
        }
        // 天线窗（后壁上方长槽，PETG 透波，远离金属/电池）
        translate([-esp_bay_l / 2 - 2, -18, esp_bay_h - 18])
            cube([8, 36, 10]);
        // USB/BOOT 调试窗（右侧壁；x 4..24，避让 +x 侧角柱 x>=27.5）
        translate([4, esp_bay_w / 2 - 4, 12])
            cube([20, 10, 12]);
        // 走线孔：电源入/出 Ø8（后壁下方）、继电器触点对 Ø8（另一侧）
        translate([-esp_bay_l / 2 - 2, 16, 14])
            rotate([0, 90, 0]) cylinder(h = 10, d = 8);
        translate([-esp_bay_l / 2 - 2, -10, 14])
            rotate([0, 90, 0]) cylinder(h = 10, d = 8);
        // 4x M3 铜柱孔（ESP32 与继电器模块安装位；z -1..6 贯穿底板，不与底面共面）
        for (xx = [-20, 20], yy = [-16, 16]) {
            translate([xx, yy, -1]) cylinder(h = 7, d = m3_hole_d);
        }
        // 底部 M3 安装耳孔（对齐耳中心；上下各多伸 1mm 贯通）
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * esp_ear_x, sy * esp_ear_y, -1])
                cylinder(h = esp_ear_h + 2, d = m3_hole_d);
        }
        // 盖板螺柱孔（M3，沿 z 贯通螺柱 z -1..esp_bay_h+1）
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * esp_screw_x, sy * esp_screw_y, -1])
                cylinder(h = esp_bay_h + 2, d = m3_hole_d);
        }
    }
}

module esp_lid() {
    difference() {
        rbox(esp_bay_l + 4, esp_bay_w + 4, 3, 6);
        // 散热/走线小槽（非天线区）
        for (yy = [-18, -12, -6]) {
            translate([-15, yy - 1.5, -1]) cube([30, 3, 5]);
        }
        // 4x M3 螺钉孔：与盒内角螺柱同中心 (±31.5, ±26.5)，距盖板圆角边 >=4.4mm
        for (sx = [-1, 1], sy = [-1, 1]) {
            translate([sx * esp_screw_x, sy * esp_screw_y, -1])
                cylinder(h = 5, d = m3_hole_d);
        }
    }
}

if (part == "box" || part == "both") esp_box();
if (part == "lid" || part == "both") {
    if (part == "both") translate([0, 85, 0]) esp_lid(); else esp_lid();
}
