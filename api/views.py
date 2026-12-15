from rest_framework import viewsets, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes
from django.contrib.auth.models import User
from django.db.models import Exists, OuterRef
from userauth.models import Like, Profile, Post
from .serializers import UserSerializer, ProfileSerializer, PostSerializer

class PostViewSet(viewsets.ModelViewSet):
    queryset = Post.objects.select_related('user').order_by('-created_AT', '-pk')
    serializer_class = PostSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        posts = super().get_queryset()
        if self.request.user.is_authenticated:
            likes = Like.objects.filter(post_id=OuterRef('pk'), user=self.request.user)
            posts = posts.annotate(viewer_liked=Exists(likes))
        return posts

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def register_user(request):
    username = request.data.get('username')
    password = request.data.get('password')
    email = request.data.get('email')

    if User.objects.filter(username=username).exists():
        return Response({'error': 'Username already exists'}, status=status.HTTP_400_BAD_REQUEST)

    user = User.objects.create_user(username=username, password=password, email=email)
    Profile.objects.create(user=user, id_user=user.id)
    
    return Response({'message': 'User created successfully!'}, status=status.HTTP_201_CREATED)
