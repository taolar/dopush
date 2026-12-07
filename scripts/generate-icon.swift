#!/usr/bin/env swift
import AppKit
import CoreGraphics
import Foundation

// 为「dopush」绘制 macOS 圆角矩形高清应用图标（深海蓝青渐变 + 高速双箭入仓几何徽标）
guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: generate-icon.swift <output.iconset>\n", stderr)
    exit(1)
}

let outDir = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

let specs: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

func renderIcon(size: Int) -> Data {
    let s = CGFloat(size)
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: size,
        pixelsHigh: size,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext

    let inset = s * 0.08
    let rect = CGRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
    let radius = rect.width * 0.225
    let bgPath = CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)

    // 渐变底色（深靛蓝 -> 极光青）
    ctx.saveGState()
    ctx.addPath(bgPath)
    ctx.clip()
    let cs = CGColorSpaceCreateDeviceRGB()
    let colors = [
        CGColor(red: 0.05, green: 0.12, blue: 0.28, alpha: 1.0),
        CGColor(red: 0.07, green: 0.34, blue: 0.56, alpha: 1.0),
        CGColor(red: 0.09, green: 0.58, blue: 0.68, alpha: 1.0),
    ] as CFArray
    let grad = CGGradient(colorsSpace: cs, colors: colors, locations: [0.0, 0.55, 1.0])!
    ctx.drawLinearGradient(
        grad,
        start: CGPoint(x: rect.minX, y: rect.minY),
        end: CGPoint(x: rect.maxX, y: rect.maxY),
        options: []
    )
    ctx.restoreGState()

    // 柔和内高光边框
    ctx.addPath(bgPath)
    ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.22))
    ctx.setLineWidth(max(1.0, s * 0.015))
    ctx.strokePath()

    // 下半部分：群晖金库托盘底座（圆角U形仓体）
    let trayW = rect.width * 0.62
    let trayH = rect.height * 0.24
    let trayX = rect.midX - trayW / 2
    let trayY = rect.minY + rect.height * 0.18
    let trayRect = CGRect(x: trayX, y: trayY, width: trayW, height: trayH)
    let trayPath = CGPath(roundedRect: trayRect, cornerWidth: trayH * 0.35, cornerHeight: trayH * 0.35, transform: nil)
    ctx.addPath(trayPath)
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.92))
    ctx.fillPath()

    // 仓体右侧万兆指示绿灯
    let ledR = max(1.2, rect.width * 0.038)
    ctx.setFillColor(CGColor(red: 0.14, green: 0.80, blue: 0.45, alpha: 1.0))
    ctx.fillEllipse(in: CGRect(
        x: trayRect.maxX - trayH * 0.68,
        y: trayRect.midY - ledR,
        width: ledR * 2,
        height: ledR * 2
    ))

    // 上半部分：高速双线并行箭头直指入仓（象征多进程万兆并发）
    let strokeW = max(1.5, rect.width * 0.075)
    ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.96))
    ctx.setLineWidth(strokeW)
    ctx.setLineCap(.round)
    ctx.setLineJoin(.round)

    let shaftTop = rect.maxY - rect.height * 0.19
    let shaftBot = trayRect.maxY + rect.height * 0.10
    let cx = rect.midX

    // 中心高速箭杆
    ctx.move(to: CGPoint(x: cx, y: shaftTop))
    ctx.addLine(to: CGPoint(x: cx, y: shaftBot))
    ctx.strokePath()

    // 箭头 V 形翼
    let wingW = rect.width * 0.19
    let wingH = rect.height * 0.15
    ctx.move(to: CGPoint(x: cx - wingW, y: shaftBot + wingH))
    ctx.addLine(to: CGPoint(x: cx, y: shaftBot))
    ctx.addLine(to: CGPoint(x: cx + wingW, y: shaftBot + wingH))
    ctx.strokePath()

    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

for (name, sz) in specs {
    let data = renderIcon(size: sz)
    try data.write(to: outDir.appendingPathComponent(name))
}
