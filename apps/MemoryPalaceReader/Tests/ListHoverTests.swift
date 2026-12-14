import Foundation

@main enum ListHoverTests {
    static func main() {
        let gate=ListHover(), ids=(0..<500).map{_ in UUID()}
        var paints:[String]=[]
        func hit(_ i:Int,_ inside:Bool){gate.hit(ids[i],inside){paints.append("\(i):\($0)")}}
        hit(0,true)
        gate.setScrolling(true)
        for i in 1..<ids.count {hit(i,true);hit(i-1,false)}
        precondition(paints==["0:true","0:false"])
        gate.setScrolling(false)
        precondition(paints.last=="499:true" && paints.count==3)
        hit(499,true);hit(1,false)
        precondition(paints.count==3)
        gate.setScrolling(true);hit(499,false);gate.setScrolling(false)
        precondition(paints.count==4 && paints.last=="499:false")
        hit(1,true);hit(2,true);hit(1,false);hit(2,false)
        precondition(paints.suffix(4)==["1:true","1:false","2:true","2:false"])
        print("500 row crossings: no intermediate paints; final hover restoration, disappearance and idle tracking passed.")
    }
}
