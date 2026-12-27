import SwiftUI

extension Color {
    static let ink=Color(red:0.045,green:0.055,blue:0.120)
    static let cream=Color(red:1,green:0.86,blue:0.66)
    static let lilac=Color(red:0.76,green:0.74,blue:1)
    static let dusk=Color(red:0.70,green:0.73,blue:0.84)
    static let panel=Color(red:0.105,green:0.124,blue:0.229)
}
struct Gilt: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration:Configuration) -> some View {
        configuration.label.font(.headline).frame(maxWidth:.infinity).frame(minHeight:50)
            .foregroundStyle(Color.ink)
            .background(LinearGradient(colors:[Color(red:1,green:0.94,blue:0.81),.cream,Color(red:0.94,green:0.72,blue:0.65)],startPoint:.topLeading,endPoint:.bottomTrailing),in:RoundedRectangle(cornerRadius:16))
            .overlay(RoundedRectangle(cornerRadius:16).stroke(.white.opacity(0.5),lineWidth:0.65))
            .scaleEffect(configuration.isPressed ? 0.98 : 1).opacity(enabled ? 1:0.43)
    }
}
extension View {
    func slab() -> some View {
        self.padding(17)
            .background(LinearGradient(colors:[.panel,.panel.opacity(0.55)],startPoint:.topLeading,endPoint:.bottomTrailing),in:RoundedRectangle(cornerRadius:21))
            .overlay(RoundedRectangle(cornerRadius:21).stroke(.white.opacity(0.105),lineWidth:0.8))
    }
    func inputLook() -> some View {
        self.padding(13).frame(minHeight:48)
            .background(Color.black.opacity(0.20),in:RoundedRectangle(cornerRadius:13))
            .overlay(RoundedRectangle(cornerRadius:13).stroke(Color.lilac.opacity(0.22)))
            .textInputAutocapitalization(.never).autocorrectionDisabled()
    }
}
struct Kicker: View {
    var label:String
    init(_ label:String) { self.label=label }
    var body: some View {
        HStack(spacing:9) {
            Image(systemName:"sparkle").font(.caption2).foregroundStyle(Color.cream)
            Text(label).font(.headline)
            Rectangle().fill(LinearGradient(colors:[Color.lilac.opacity(0.27),.clear],startPoint:.leading,endPoint:.trailing)).frame(height:1)
        }
    }
}
struct Aurora: View {
    var body:some View {
        ZStack(alignment:.topTrailing) {
            Color.ink
            RadialGradient(colors:[Color(red:0.23,green:0.2,blue:0.43).opacity(0.67),.clear],center:.topTrailing,startRadius:1,endRadius:570)
            RadialGradient(colors:[Color(red:0.12,green:0.22,blue:0.39).opacity(0.35),.clear],center:.bottomLeading,startRadius:1,endRadius:430)
        }.ignoresSafeArea()
    }
}
private enum ArtworkCache {
    // Decode off the UI thread once per process, shared across redraws.
    static let hero = Task.detached(priority: .userInitiated) { () -> UIImage? in
        guard let file=Bundle.main.url(forResource:"hero",withExtension:"jpg"),
              let bitmap=UIImage(contentsOfFile:file.path) else { return nil }
        return bitmap.preparingForDisplay() ?? bitmap
    }
}
struct Art: View {
    @State private var cached: UIImage?
    let height:CGFloat
    var body:some View {
        GeometryReader { proxy in
            let width=proxy.size.width
            ZStack {
                if let bitmap=cached {
                    Image(uiImage:bitmap).resizable().scaledToFill()
                        .frame(width:width,height:height,alignment:.trailing).clipped()
                }
                LinearGradient(stops:[.init(color:.ink.opacity(0.08),location:0),.init(color:.ink.opacity(0.07),location:0.42),.init(color:.ink,location:1)],startPoint:.top,endPoint:.bottom)
                LinearGradient(colors:[.ink.opacity(0.83),.ink.opacity(0.18),.clear],startPoint:.leading,endPoint:.trailing)
                Stars().allowsHitTesting(false)
            }
        }.frame(height:height).accessibilityHidden(true).task {
            let image=await ArtworkCache.hero.value
            if !Task.isCancelled { cached=image }
        }
    }
}
struct Stars:View {
    @Environment(\.scenePhase) var phase
    @State private var showing=true
    @State private var conserve=ProcessInfo.processInfo.isLowPowerModeEnabled
    @Environment(\.accessibilityReduceMotion) var reduce
    var body: some View {
        TimelineView(.animation(minimumInterval:1.0/20,paused:reduce || conserve || !showing || phase != .active)) { frame in
            Canvas { ctx,size in
                let t=frame.date.timeIntervalSinceReferenceDate
                for i in 0..<25 {
                    let idx=Double(i)
                    let x=(idx*0.618+0.12).truncatingRemainder(dividingBy:1)*size.width
                    let y=(idx*0.377+0.03).truncatingRemainder(dividingBy:1)*size.height+sin(t*0.7+idx)*6
                    let r=1.7+sin(t*1.2+idx)*1.4
                    var path=Path()
                    path.move(to:CGPoint(x:x-r,y:y))
                    path.addLine(to:CGPoint(x:x,y:y-r*1.5))
                    path.addLine(to:CGPoint(x:x+r,y:y))
                    path.addLine(to:CGPoint(x:x,y:y+r*1.5))
                    path.closeSubpath()
                    ctx.fill(path,with:.color(.cream.opacity(0.20+r*0.19)))
                }
            }
        }
        .onAppear { showing=true }.onDisappear { showing=false }
        .onReceive(NotificationCenter.default.publisher(for: .NSProcessInfoPowerStateDidChange)) { _ in
            conserve=ProcessInfo.processInfo.isLowPowerModeEnabled
        }
    }
}
struct Intro:View {
    @State private var appear=false
    @Environment(\.accessibilityReduceMotion) var reduce
    var body:some View {
        ZStack {
            Aurora()
            Stars()
            VStack(spacing:23) {
                ZStack {
                    ForEach(0..<3,id:\.self) { i in
                        Circle().trim(from:0.08,to:0.87).stroke(Color.cream.opacity(0.8-Double(i)*0.22),lineWidth:0.8)
                            .frame(width:CGFloat(78+i*23),height:CGFloat(78+i*23))
                            .rotationEffect(.degrees(Double(i)*71+(appear ? 115:0)))
                    }
                    Image(systemName:"moon.stars.fill").font(.system(size:34)).foregroundStyle(Color.cream)
                        .shadow(color:.cream.opacity(0.4),radius:17)
                }.scaleEffect(appear ? 1:0.73)
                Text("云 渡").font(.system(size:30,weight:.medium,design:.serif)).tracking(6)
                Text("Y U N D U   /   4 . 2 . 3").font(.caption2).foregroundStyle(Color.cream)
            }.opacity(appear ? 1:0.3)
        }.onAppear { withAnimation(.easeOut(duration:reduce ? 0:0.85)) { appear=true } }
    }
}
struct LineItem:View {
    let icon:String
    let title:String
    var detail:String=""
    var action:()->Void
    var body:some View {
        Button(action:action) {
            HStack(spacing:13) {
                Image(systemName:icon).font(.system(size:17)).foregroundStyle(Color.cream).frame(width:24)
                Text(title).font(.body.weight(.medium)).foregroundStyle(.white)
                Spacer(minLength:6)
                if !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(Color.dusk).lineLimit(1).truncationMode(.middle) }
                Image(systemName:"chevron.right").font(.caption2.bold()).foregroundStyle(Color.dusk.opacity(0.66))
            }.frame(minHeight:48).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
}
struct Dial:View {
    let label:String
    let amount:Double
    let color:Color
    var body:some View {
        VStack(spacing:11) {
            ZStack {
                Circle().trim(from:0,to:0.8).stroke(.white.opacity(0.09),style:StrokeStyle(lineWidth:4,lineCap:.round)).rotationEffect(.degrees(126))
                Circle().trim(from:0,to:CGFloat(max(0,min(100,amount)))*0.008)
                    .stroke(color,style:StrokeStyle(lineWidth:4,lineCap:.round)).rotationEffect(.degrees(126))
                    .shadow(color:color.opacity(0.36),radius:4).animation(.easeInOut(duration:0.65),value:amount)
                Text(String(format:"%.0f%%",amount)).monospacedDigit().font(.system(size:17,weight:.medium,design:.rounded)).minimumScaleFactor(0.7)
            }.frame(maxWidth:78).aspectRatio(1,contentMode:.fit)
            Text(label).font(.caption).foregroundStyle(Color.dusk).padding(.top,-14)
        }.frame(maxWidth:.infinity)
    }
}
