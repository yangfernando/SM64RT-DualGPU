// Diagnostic maps from pairs of host RGBA16F buffers. No game assets are packaged.
#include <DirectXPackedVector.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

using namespace DirectX::PackedVector;
namespace fs=std::filesystem;
using Pixel=std::array<HALF,4>;

static int dimension(const std::string& value) {
    int n=0;
    const auto end=value.data()+value.size();
    auto result=std::from_chars(value.data(),end,n);
    if (result.ec!=std::errc{} || result.ptr!=end || n<1 || n>8192)
        throw std::invalid_argument("Invalid dimension");
    return n;
}

struct Map {
    std::vector<unsigned char> data;
    size_t changed=0;
    double sum=0, peak=0;
    explicit Map(size_t count):data(count) {}

    void add(size_t i,const Pixel& a,const Pixel& b) {
        double largest=0;
        // The Gaussian shader writes RGB. Its fourth channel carries no history.
        for (size_t c=0;c<3;++c) {
            double diff=std::abs(double(XMConvertHalfToFloat(a[c]))-XMConvertHalfToFloat(b[c]));
            if (!std::isfinite(diff)) throw std::runtime_error("Nonfinite GI RGB at pixel "+std::to_string(i));
            sum+=diff*diff;
            largest=std::max(largest,diff);
        }
        peak=std::max(peak,largest);
        if (largest>0) {
            ++changed;
            // Black always means exact RGB equality. White saturates at 1/16.
            data[i]=static_cast<unsigned char>(std::ceil(std::min(255.,largest*16*255)));
        }
    }

    void write(const fs::path& folder,const char* label,int w,int h) const {
        std::ofstream out;
        out.exceptions(std::ios::failbit|std::ios::badbit);
        out.open(folder/(std::string(label)+".pgm"),std::ios::binary);
        out<<"P5\n"<<w<<' '<<h<<"\n255\n";
        out.write(reinterpret_cast<const char*>(data.data()),std::streamsize(data.size()));
        out.close();
        std::cout<<'"'<<label<<"\":{\"changed\":"<<changed<<",\"rgb_max\":"<<peak
                 <<",\"rgb_rmse\":"<<std::sqrt(sum/(3.*data.size()))<<'}';
    }
};

int main(int argc,char** argv) try {
    if (argc!=6) throw std::invalid_argument("filter_diff WIDTH HEIGHT SINGLE_PREFIX DUAL_PREFIX NEW_FOLDER");
    const int w=dimension(argv[1]), h=dimension(argv[2]);
    const size_t count=size_t(w)*h;
    std::array<std::ifstream,4> files;
    std::array<std::vector<Pixel>,4> rows;
    for (size_t j=0;j<4;++j) {
        const auto path=std::string(argv[3+j%2])+(j<2 ? ".rgba16f" : "-filtered.rgba16f");
        if (fs::file_size(path)!=count*sizeof(Pixel)) throw std::runtime_error("Invalid capture length: "+path);
        files[j].exceptions(std::ios::failbit|std::ios::badbit);
        files[j].open(path,std::ios::binary);
        rows[j].resize(w);
    }
    Map before(count),after(count),effect(count);
    for (int y=0;y<h;++y) {
        for (size_t j=0;j<4;++j)
            files[j].read(reinterpret_cast<char*>(rows[j].data()),std::streamsize(w*sizeof(Pixel)));
        for (int x=0;x<w;++x) {
            const size_t i=size_t(y)*w+x;
            before.add(i,rows[0][x],rows[1][x]);
            after.add(i,rows[2][x],rows[3][x]);
            effect.add(i,rows[1][x],rows[3][x]);
        }
    }
    const fs::path folder(argv[5]);
    if (!fs::create_directory(folder)) throw std::runtime_error("Expected a new map directory");
    std::cout.precision(12);
    std::cout<<"{\"pixels\":"<<count<<',';
    before.write(folder,"before",w,h);
    std::cout<<',';
    after.write(folder,"after",w,h);
    std::cout<<',';
    effect.write(folder,"dual_filter_change",w,h);
    std::cout<<"}\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr<<"filter_diff: "<<e.what()<<'\n';
    return 1;
}
